"""Katalog yenileme: ağ katmanından adresleri alır, depolama katmanına yazar."""
import sqlite3
import time

from .. import config
from ..core.sites import Site, keep_url
from ..scraper.client import AsyncScraper
from ..scraper.errors import Blocked, FetchError
from ..scraper.sitemap import collect_urls, site_sitemaps
from ..storage import catalog_repo


async def refresh_site(conn: sqlite3.Connection, scraper: AsyncScraper, site: Site) -> str:
    """Hata olursa eski katalog korunur, hata yalnızca kaydedilir. Sonucu döndürür.

    Yeni sitemap eskisinin yarısından az adres döndürürse (bozuk veya yarım sitemap)
    eski katalog silinmez; Watch Price Checker prototipindeki "şüpheli tarama" kuralı.
    """
    try:
        sitemaps = await site_sitemaps(scraper, site)
        urls = {url for url in await collect_urls(scraper, sitemaps) if keep_url(site, url)}
    except FetchError as exc:
        blocked = isinstance(exc, Blocked)
        catalog_repo.set_error(conn, site.key, catalog_repo.CATALOG_BLOCKED if blocked else str(exc)[:300])
        return "blocked" if blocked else "error"
    previous = catalog_repo.url_count(conn, site.key)
    if previous and len(urls) < previous * config.CATALOG_MIN_KEEP_RATIO:
        catalog_repo.set_error(conn, site.key, f"Şüpheli sitemap: {len(urls)}/{previous} adres; eski liste korundu",
                               touch=True)
        return "suspect"
    catalog_repo.replace_urls(conn, site, urls, time.time())
    return "done"


async def ensure_fresh(conn: sqlite3.Connection, scraper: AsyncScraper, site: Site) -> None:
    async with scraper.lock_for(f"catalog:{site.key}"):
        if not catalog_repo.is_fresh(conn, site.key):
            await refresh_site(conn, scraper, site)
