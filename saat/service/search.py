"""Kullanıcının saatini tüm satıcılarda arar ve sonucu arşive yazar.

Bu katman orkestrasyondur: ağ (`scraper`), ayrıştırma (`core.productpage`) ve
depolama (`storage`) birbirini tanımaz; hepsini burası birleştirir.

Dayanıklılık kuralları:
- Bir sitenin hatası diğerlerini durdurmaz (`gather(return_exceptions=True)`).
- Her site için süre bütçesi ve üst üste hata sınırı vardır.
- Teklifler site başına tek işlemde (transaction) yazılır; yarım kalan yazma olmaz.
- İptal (kullanıcı silerse, uygulama kapanırsa) taramayı "interrupted" olarak kapatır.
- Tarama hangi yoldan biterse bitsin `run` kaydı "running" durumunda kalmaz.
"""
import asyncio
import logging
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field

from .. import config
from ..core.productpage import ProductPage, parse_product
from ..core.query import ParsedQuery, slug_label
from ..core.references import brand_key, extract_reference
from ..core.sites import SITES, Site
from ..core.textnorm import compact, slug_of
from ..scraper.client import AsyncScraper
from ..scraper.errors import Blocked, FetchError, RobotsDenied
from ..storage import catalog_repo, db
from . import catalog_sync

BLOCKED_NOTE = "Fiyat okunamadı; site otomatik erişime izin vermiyor"
log = logging.getLogger(__name__)


@dataclass
class _SiteScan:
    """Bir sitenin arama boyunca paylaşılan durumu."""
    site: Site
    deadline: float = float("inf")
    fetched: set[str] = field(default_factory=set)
    pages: list[ProductPage] = field(default_factory=list)
    stopped: str | None = None  # Doluysa bu siteye başka istek atılmaz
    blocked: bool = False


@dataclass
class SearchContext:
    conn: sqlite3.Connection
    scraper: AsyncScraper
    run_id: int
    use_cache: bool
    settings: config.SearchSettings
    pending_cache: list = field(default_factory=list)  # (url, sayfa): teklifle aynı işlemde yazılır


def _is_relevant(page: ProductPage, query: ParsedQuery) -> bool:
    if query.brand and page.brand and page.brand != query.brand:
        return False
    return query.matches(compact(f"{page.title} {page.reference or ''} {slug_of(page.url)}"))


def link_only_page(url: str, query: ParsedQuery | None) -> ProductPage | None:
    """Fiyatı okunamayan ilan: yalnızca modelin o sitede olduğu ve bağlantısı bilinir."""
    slug = slug_of(url)
    brand = brand_key(slug) or (query.brand if query else None)
    reference = extract_reference(brand, [slug]) if brand in ("longines", "tissot", "casio") else None
    # Kod içermeyen adres kategori sayfası olabilir; kullanıcıyı oraya yanıltmayalım.
    if not reference and not (query and query.has_code):
        return None
    return ProductPage(url=url, title=slug_label(slug), brand=brand, reference=reference,
                       gtin=None, price_kurus=db.NO_PRICE, availability="unknown")


async def _read_page(ctx: SearchContext, url: str) -> ProductPage | None:
    if ctx.use_cache:
        cached = db.cached_page(ctx.conn, url)
        if cached is not db.CACHE_MISS:
            return ProductPage(**cached) if cached else None
    html = await ctx.scraper.get_text(url, use_cache=ctx.use_cache)
    page = parse_product(html, url)
    ctx.pending_cache.append((url, page))
    return page


def _save(ctx: SearchContext, scan: _SiteScan | None, pages: list[ProductPage], nearest: bool = False) -> None:
    """Teklifler ve sayfa önbelleği tek işlemde yazılır (sayfa başına ayrı commit yok)."""
    if not pages and not ctx.pending_cache:
        return
    cache, ctx.pending_cache = ctx.pending_cache, []
    with ctx.conn:
        for url, page in cache:
            db.store_page(ctx.conn, url, page)
        if pages and scan is not None:
            db.add_offers(ctx.conn, ctx.run_id, scan.site.key, pages, nearest=nearest)


async def _scan_urls(ctx: SearchContext, scan: _SiteScan, urls: list[str], query: ParsedQuery | None) -> None:
    failures, found = 0, []
    try:
        for position, url in enumerate(urls):
            if scan.stopped:
                return
            if time.monotonic() >= scan.deadline:
                scan.stopped = "Süre doldu, bazı sayfalar okunamadı"
                return
            scan.fetched.add(url)
            try:
                page = await _read_page(ctx, url)
            except RobotsDenied:
                continue
            except Blocked:
                scan.stopped, scan.blocked = BLOCKED_NOTE, True
                found.extend(p for p in (link_only_page(u, query) for u in urls[position:]) if p)
                return
            except FetchError:
                failures += 1
                if failures >= ctx.settings.max_consecutive_failures:
                    scan.stopped = "Site yanıt vermiyor"
                continue
            failures = 0
            if page and (query is None or _is_relevant(page, query)):
                scan.pages.append(page)
                found.append(page)
    finally:
        _save(ctx, scan, found)  # Hata veya iptalde de o ana kadar okunanlar kaybolmaz.


def _publish_status(ctx: SearchContext, scan: _SiteScan) -> None:
    status = "blocked" if scan.blocked else ("partial" if scan.stopped else "done")
    with ctx.conn:
        db.set_site_status(ctx.conn, ctx.run_id, scan.site.key, status, scan.stopped)


async def _first_pass(ctx: SearchContext, scan: _SiteScan, query: ParsedQuery) -> None:
    site = scan.site
    with ctx.conn:
        db.set_site_status(ctx.conn, ctx.run_id, site.key, "searching")
    # Eldeki katalog kullanılır; eskiyse arka planda yenilenir. Arama beklemez.
    if not catalog_repo.has_urls(ctx.conn, site.key):
        await catalog_sync.ensure_fresh(ctx.conn, ctx.scraper, site)
    scan.deadline = time.monotonic() + ctx.settings.site_budget_seconds
    if not catalog_repo.has_urls(ctx.conn, site.key):
        scan.blocked = catalog_repo.catalog_error(ctx.conn, site.key) == catalog_repo.CATALOG_BLOCKED
        scan.stopped = BLOCKED_NOTE if scan.blocked else "Ürün listesi alınamadı"
    else:
        urls = catalog_repo.find_urls(ctx.conn, site.key, query)
        await _scan_urls(ctx, scan, urls, query)
    _publish_status(ctx, scan)


async def _cross_pass(ctx: SearchContext, scan: _SiteScan, references: list[str]) -> None:
    """Adresinde model adı geçmeyen ilanları, başka sitede bulunan referansla yakalar."""
    urls: list[str] = []
    for reference in references:
        for url in catalog_repo.find_reference(ctx.conn, scan.site.key, reference):
            if url not in scan.fetched and url not in urls:
                urls.append(url)
    if not urls:
        return
    if scan.stopped:
        if scan.blocked:
            _save(ctx, scan, [p for p in (link_only_page(u, None) for u in urls) if p])
        return
    await _scan_urls(ctx, scan, urls, None)
    _publish_status(ctx, scan)


async def _nearest_for_site(ctx: SearchContext, scan: _SiteScan, brand: str, code: str) -> None:
    if scan.stopped:
        return
    found = []
    try:
        for url in catalog_repo.nearest_urls(ctx.conn, scan.site.key, brand, code):
            if time.monotonic() >= scan.deadline:
                return
            try:
                page = await _read_page(ctx, url)
            except FetchError:
                return  # Yakın model için engelli siteye bağlantı eklemeye değmez.
            if page and page.brand == brand and page.availability != "out_of_stock":
                found.append(page)
    finally:
        _save(ctx, scan, found, nearest=True)


async def _nearest_pass(ctx: SearchContext, scans: list[_SiteScan], query: ParsedQuery) -> None:
    """Aranan model stokta bulunamadıysa aynı markanın en yakın kodlu modellerini arar."""
    pages = [page for scan in scans for page in scan.pages]
    if any(page.availability != "out_of_stock" for page in pages):
        return
    brand = query.brand or next((page.brand for page in pages if page.brand), None)
    code = query.codes[0] if query.codes else next((compact(p.reference) for p in pages if p.reference), None)
    if brand and code:
        await asyncio.gather(*(_nearest_for_site(ctx, scan, brand, code) for scan in scans),
                             return_exceptions=True)


def _record_failures(ctx: SearchContext, scans: list[_SiteScan], results: list) -> None:
    with ctx.conn:
        for scan, result in zip(scans, results):
            if isinstance(result, Exception):
                log.warning("Site taraması hata verdi: %s: %r", scan.site.key, result)
                scan.stopped = type(result).__name__
                db.set_site_status(ctx.conn, ctx.run_id, scan.site.key, "error", scan.stopped)


class SearchGate:
    """Aynı anda yürütülen arama sayısını sınırlar (kabul denetimi). Fazlası sırada bekler."""

    def __init__(self, limit: int | None = None) -> None:
        self.limit = limit or config.SEARCH.max_active_searches
        self._sem = asyncio.Semaphore(self.limit)
        self.active = self.peak = self.waiting = 0

    async def __aenter__(self):
        self.waiting += 1
        try:
            await self._sem.acquire()
        finally:
            self.waiting -= 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        return self

    async def __aexit__(self, *exc):
        self.active -= 1
        self._sem.release()


async def run_search(conn: sqlite3.Connection, scraper: AsyncScraper, run_id: int, query: ParsedQuery,
                     sites: tuple[Site, ...] = SITES, use_cache: bool = True,
                     settings: config.SearchSettings | None = None, gate: SearchGate | None = None) -> None:
    if gate is None:
        await _run_search(conn, scraper, run_id, query, sites, use_cache, settings)
        return
    try:
        async with gate:
            await _run_search(conn, scraper, run_id, query, sites, use_cache, settings)
    except asyncio.CancelledError:  # Sırada beklerken iptal edilen tarama da kapatılır.
        with conn:
            if db.active_run_id(conn, run_id):
                db.finish_run(conn, run_id, "interrupted")
        raise


async def _run_search(conn: sqlite3.Connection, scraper: AsyncScraper, run_id: int, query: ParsedQuery,
                      sites: tuple[Site, ...], use_cache: bool, settings: config.SearchSettings | None) -> None:
    ctx = SearchContext(conn, scraper, run_id, use_cache, settings or config.SEARCH)
    scans = [_SiteScan(site) for site in sites]
    status = "done"
    try:
        results = await asyncio.gather(*(_first_pass(ctx, scan, query) for scan in scans), return_exceptions=True)
        _record_failures(ctx, scans, results)
        # Kodla aranan modelde ikinci tur yeni bir şey bulmaz; arama hızlı biter.
        if not query.has_code:
            counts = Counter(page.reference for scan in scans for page in scan.pages if page.reference)
            references = [ref for ref, _ in counts.most_common(ctx.settings.max_cross_references)]
            results = await asyncio.gather(*(_cross_pass(ctx, scan, references) for scan in scans),
                                           return_exceptions=True)
            _record_failures(ctx, scans, results)
        await _nearest_pass(ctx, scans, query)
    except asyncio.CancelledError:
        status = "interrupted"
        raise
    except Exception:  # Beklenmeyen hata uygulamayı düşürmez; tarama hatalı olarak kapanır.
        log.exception("Arama beklenmedik şekilde durdu (run %s)", run_id)
        status = "error"
    finally:
        try:
            _save(ctx, None, [])
            with conn:
                db.finish_run(conn, run_id, status)
        except sqlite3.Error:
            log.exception("Tarama kapatılamadı (run %s)", run_id)
