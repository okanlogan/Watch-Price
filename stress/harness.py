"""Stres ve kaos testlerinin ortak düzeneği: ölçüm, eşzamanlı arama ve doğruluk denetimi."""
import asyncio
import gc
import os
import sqlite3
import statistics
import time
import tracemalloc
from dataclasses import dataclass, field
from pathlib import Path

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

from saat import config
from saat.core import sites as site_registry
from saat.core.query import parse_query
from saat.scraper.client import AsyncScraper
from saat.service import archive, catalog_sync, search
from saat.storage import db
from tests.mockshop import World


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(p * len(ordered)))]


class ResourceMonitor:
    """Süreç belleği (RSS), CPU ve olay döngüsü gecikmesini arka planda örnekler."""

    def __init__(self, interval: float = 0.05) -> None:
        self.interval = interval
        self.rss: list[int] = []
        self.loop_lag: list[float] = []
        self._task = None
        self._process = psutil.Process(os.getpid()) if psutil else None
        self._cpu_start = None
        self._wall_start = None

    async def __aenter__(self):
        if self._process:
            self._cpu_start = self._process.cpu_times()
        self._wall_start = time.perf_counter()
        self._task = asyncio.ensure_future(self._run())
        return self

    async def __aexit__(self, *exc):
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        self.wall = time.perf_counter() - self._wall_start
        if self._process:
            end = self._process.cpu_times()
            self.cpu = (end.user - self._cpu_start.user) + (end.system - self._cpu_start.system)
        else:
            self.cpu = time.process_time()

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            start = loop.time()
            await asyncio.sleep(self.interval)
            self.loop_lag.append(max(0.0, loop.time() - start - self.interval))
            if self._process:
                self.rss.append(self._process.memory_info().rss)

    def summary(self) -> dict:
        mb = 1024 * 1024
        return {
            "wall_s": round(self.wall, 3), "cpu_s": round(self.cpu, 3),
            "cpu_util_pct": round(self.cpu / self.wall * 100, 1) if self.wall else None,
            "rss_peak_mb": round(max(self.rss) / mb, 1) if self.rss else None,
            "rss_end_mb": round(self.rss[-1] / mb, 1) if self.rss else None,
            "loop_lag_ms": {"p50": round((pct(self.loop_lag, .5) or 0) * 1000, 2),
                            "p99": round((pct(self.loop_lag, .99) or 0) * 1000, 2),
                            "max": round(max(self.loop_lag, default=0) * 1000, 2)},
        }


def rss_mb() -> float | None:
    if not psutil:
        return None
    gc.collect()
    return round(psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024, 1)


@dataclass
class SearchOutcome:
    ref_key: str
    seconds: float
    run_id: int | None = None
    error: str | None = None
    found: bool = False
    expected_sellers: int = 0
    seller_count: int = 0
    expected_best: int | None = None
    best: int | None = None
    wrong_prices: list = field(default_factory=list)  # (site, kayıtlı, doğru)


def install_sites(sites) -> None:
    site_registry.SITES, site_registry.SITES_BY_KEY = tuple(sites), {s.key: s for s in sites}


async def refresh_catalogs(db_path: Path, scraper: AsyncScraper, sites) -> dict:
    conn = db.connect(db_path)
    try:
        results = await asyncio.gather(*(catalog_sync.refresh_site(conn, scraper, s) for s in sites),
                                       return_exceptions=True)
    finally:
        conn.close()
    return {site.key: (r if isinstance(r, str) else f"HATA {type(r).__name__}: {r}") for site, r in zip(sites, results)}


def check_against_truth(conn: sqlite3.Connection, world: World, watch, search_id: int, run_id: int,
                        outcome: SearchOutcome) -> None:
    query = parse_query(f"{watch.brand} {watch.reference}")
    detail = archive.search_detail(conn, search_id, query.required)
    truth = {site: v for (site, ref), v in world.stock.items() if ref == watch.ref_key}
    in_stock = [price for price, availability in truth.values() if availability == "InStock"]
    outcome.expected_sellers = len(truth)
    outcome.expected_best = min(in_stock) if in_stock else None
    product = next((p for p in detail["products"] if p.reference == watch.ref_key), None)
    if product:
        outcome.found = True
        outcome.seller_count = product.seller_count
        outcome.best = product.best_kurus
    # Veritabanına yazılan her fiyat, o perakendecinin gerçek fiyatı olmalı (yanlış veri asla yazılmaz).
    for row in conn.execute("SELECT site, url, price_kurus, reference FROM offer WHERE run_id=? AND price_kurus>0",
                            (run_id,)):
        slug = row["url"].rsplit("/", 1)[-1]
        offered = world.by_slug.get(slug)
        if offered is None:
            outcome.wrong_prices.append((row["site"], row["price_kurus"], "bilinmeyen ürün"))
            continue
        real = world.stock.get((row["site"], offered.ref_key))
        if real is None or real[0] != row["price_kurus"]:
            outcome.wrong_prices.append((row["site"], row["price_kurus"], real and real[0]))


async def search_one(db_path: Path, scraper: AsyncScraper, world: World, watch, sites, use_cache: bool,
                     settings: config.SearchSettings | None = None,
                     shared: sqlite3.Connection | None = None, gate=None) -> SearchOutcome:
    """Web uygulamasının yaptığı gibi arka planda arama. `shared` verilirse (yeni uygulama) tüm
    aramalar tek bağlantıyı paylaşır; verilmezse (eski uygulama) her arama kendi bağlantısını açar."""
    started = time.perf_counter()
    outcome = SearchOutcome(watch.ref_key, 0.0)
    conn = shared or db.connect(db_path)
    try:
        query = parse_query(f"{watch.brand} {watch.reference}")
        with conn:
            search_id = db.get_or_create_search(conn, query.key, query.raw, query.brand)
            run_id = db.start_run(conn, search_id, [s.key for s in sites])
        outcome.run_id = run_id
        await search.run_search(conn, scraper, run_id, query, tuple(sites), use_cache=use_cache, settings=settings,
                                gate=gate)
        outcome.seconds = time.perf_counter() - started
        check_against_truth(conn, world, watch, search_id, run_id, outcome)
    except Exception as exc:  # Stres testi bunu "çökme" olarak sayar
        outcome.error = f"{type(exc).__name__}: {exc}"
        outcome.seconds = time.perf_counter() - started
    finally:
        if shared is None:
            conn.close()
    return outcome


def retailer_coverage(conn: sqlite3.Connection, world: World, outcomes: list[SearchOutcome]) -> dict[str, dict]:
    """Perakendeci başına: taşıdığı saatlerin yüzde kaçında doğru fiyat okundu, kaç bağlantı-yalnız kayıt var."""
    result = {}
    by_run = {o.run_id: world_watch for o in outcomes if o.run_id
              for world_watch in [next(w for w in world.watches if w.ref_key == o.ref_key)]}
    for retailer in world.retailers:
        carried = correct = link_only = 0
        for run_id, watch in by_run.items():
            truth = world.stock.get((retailer, watch.ref_key))
            if truth is None:
                continue
            carried += 1
            rows = conn.execute("SELECT price_kurus FROM offer WHERE run_id=? AND site=? AND url LIKE ?",
                                (run_id, retailer, f"%/{watch.slug}")).fetchall()
            correct += any(row["price_kurus"] == truth[0] for row in rows)
            link_only += any(row["price_kurus"] == 0 for row in rows)
        result[retailer] = {"carried": carried, "correct_pct": round(100 * correct / carried, 1) if carried else None,
                            "link_only": link_only}
    return result


def site_statuses(conn: sqlite3.Connection, outcomes: list[SearchOutcome]) -> dict[str, dict]:
    statuses: dict[str, dict] = {}
    for outcome in outcomes:
        if not outcome.run_id:
            continue
        for row in conn.execute("SELECT site, status FROM run_site WHERE run_id=?", (outcome.run_id,)):
            bucket = statuses.setdefault(row["site"], {})
            bucket[row["status"]] = bucket.get(row["status"], 0) + 1
    return statuses


def summarize(outcomes: list[SearchOutcome]) -> dict:
    carried = [o for o in outcomes if o.expected_sellers]
    seconds = [o.seconds for o in outcomes]
    return {
        "searches": len(outcomes),
        "crashed": sum(o.error is not None for o in outcomes),
        "errors": sorted({o.error for o in outcomes if o.error})[:5],
        "found_pct": round(100 * sum(o.found for o in carried) / len(carried), 2) if carried else None,
        "seller_count_exact_pct": round(100 * sum(o.seller_count == o.expected_sellers for o in carried) / len(carried), 2)
        if carried else None,
        "best_price_exact_pct": round(100 * sum(o.best == o.expected_best for o in carried) / len(carried), 2)
        if carried else None,
        "wrong_prices_written": sum(len(o.wrong_prices) for o in outcomes),
        "search_latency_s": {"p50": round(pct(seconds, .5) or 0, 3), "p95": round(pct(seconds, .95) or 0, 3),
                             "p99": round(pct(seconds, .99) or 0, 3), "max": round(max(seconds, default=0), 3),
                             "mean": round(statistics.fmean(seconds), 3) if seconds else None},
    }


class MemoryTracker:
    """Python yığınının (heap) zirvesi. tracemalloc kendisi RSS ve CPU ekler; kapatılabilir."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.current = self.peak = 0

    def __enter__(self):
        if self.enabled:
            tracemalloc.start(1)
        return self

    def __exit__(self, *exc):
        if self.enabled:
            self.current, self.peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()

    def summary(self) -> dict:
        if not self.enabled:
            return {"py_heap_peak_mb": None, "py_heap_end_mb": None}
        return {"py_heap_peak_mb": round(self.peak / 1024 / 1024, 1),
                "py_heap_end_mb": round(self.current / 1024 / 1024, 1)}
