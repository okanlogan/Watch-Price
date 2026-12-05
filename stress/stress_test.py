"""Yüksek yük ve eşzamanlılık stres testi.

Sahte perakendeciler ayrı bir süreçte çalışır (ölçümlere sunucu yükü karışmaz). Aynı anda
N saat referansı M perakendecide aranır: katalog yenileme, fiyat çekme, eşleştirme,
karşılaştırma ve doğruluk denetimi. Üç tur koşulur:
  1. soğuk (önbellek boş), 2. sıcak (önbellekten), 3. "Fiyatları yenile" (önbelleksiz, ağdan).
1. ve 3. tur arasındaki bellek farkı sızıntı göstergesidir.

Kullanım:  python -m stress.stress_test --refs 240 --retailers 12 [--profile] [--out reports/x.json]
"""
import argparse
import asyncio
import cProfile
import io
import json
import pstats
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from saat import config  # noqa: E402
from saat.core.textnorm import compact  # noqa: E402
from saat.scraper.client import AsyncScraper  # noqa: E402
from saat.scraper.transport import StdlibTransport, default_transport  # noqa: E402
from saat.service import search  # noqa: E402
from saat.storage import catalog_repo, db  # noqa: E402
from stress.harness import (MemoryTracker, ResourceMonitor, install_sites, refresh_catalogs, rss_mb,  # noqa: E402
                            search_one, summarize)
from tests.mockshop import ServerProcess, World, WorldSpec, default_retailers, fetch_stats, sites_for  # noqa: E402


async def run_round(name, db_path, scraper, world, sites, use_cache, settings, shared, active_limit):
    before = scraper.stats.requests
    gate = search.SearchGate(active_limit) if active_limit else None
    async with ResourceMonitor() as monitor:
        outcomes = await asyncio.gather(*(search_one(db_path, scraper, world, w, sites, use_cache, settings, shared,
                                                     gate) for w in world.watches))
    result = {"round": name, **summarize(outcomes), **monitor.summary(),
              "network_requests": scraper.stats.requests - before}
    result["throughput_searches_per_s"] = round(len(outcomes) / monitor.wall, 1)
    result["submitted_concurrently"] = len(outcomes)
    result["active_search_peak"] = gate.peak if gate else len(outcomes)
    result["rss_after_gc_mb"] = rss_mb()
    return result


async def main(args) -> dict:
    spec = WorldSpec(seed=args.seed, n_refs=args.refs, retailers=default_retailers(args.retailers))
    world = World(spec)
    tmp = tempfile.TemporaryDirectory(prefix="saat-stres-")
    db_path = Path(tmp.name) / "stres.db"
    config.DB_PATH = db_path
    db.init(db_path)
    real_rows = 0
    if args.real_catalog:
        conn = db.connect(db_path)
        catalog_repo.seed_from_bundle(conn)
        real_rows = conn.execute("SELECT COUNT(*) FROM catalog_url").fetchone()[0]
        conn.close()
    scraper_settings = config.SCRAPER.with_(
        global_concurrency=args.global_concurrency, per_host_concurrency=args.per_host,
        min_delay=args.min_delay, request_timeout=10.0, backoff_base=0.01, backoff_max=0.2)
    search_settings = config.SEARCH.with_(site_budget_seconds=120)
    report = {"config": {"refs": args.refs, "retailers": args.retailers, "seed": args.seed,
                         "global_concurrency": args.global_concurrency, "per_host_concurrency": args.per_host,
                         "min_delay_s": args.min_delay, "transport": args.transport,
                         "active_search_limit": args.active or "sinirsiz",
                         "db_connections": "arama-basina" if args.conn_per_search else "paylasimli",
                         "real_catalog_rows": real_rows, "tracemalloc": not args.no_tracemalloc,
                         "python": sys.version.split()[0], "carried_offers": len(world.stock)}}
    report["rss_start_mb"] = rss_mb()
    with ServerProcess(spec) as ports:
        sites = sites_for(world, ports)
        install_sites(sites)
        transport = StdlibTransport() if args.transport == "stdlib" else default_transport()
        scraper = AsyncScraper(transport, scraper_settings)
        profiler = cProfile.Profile() if args.profile else None
        with MemoryTracker(enabled=not args.no_tracemalloc) as memory:
            started = time.perf_counter()
            catalog = await refresh_catalogs(db_path, scraper, sites)
            report["catalog"] = {"seconds": round(time.perf_counter() - started, 3), "results": catalog}
            shared = None if args.conn_per_search else db.connect(db_path, cache_kib=8192)
            if profiler:
                profiler.enable()
            report["rounds"] = [
                await run_round("1-soguk", db_path, scraper, world, sites, True, search_settings, shared, args.active),
                await run_round("2-sicak-onbellek", db_path, scraper, world, sites, True, search_settings, shared, args.active),
                await run_round("3-yenile-onbelleksiz", db_path, scraper, world, sites, False, search_settings, shared, args.active),
            ]
            if profiler:
                profiler.disable()
            # Sızıntı denetimi: önbelleksiz tur tekrar tekrar koşulur; bellek büyümeye devam etmemeli.
            soak = []
            for i in range(args.soak):
                lap = await run_round(f"soak-{i + 1}", db_path, scraper, world, sites, False, search_settings, shared,
                                      args.active)
                soak.append({"rss_after_gc_mb": lap["rss_after_gc_mb"], "wall_s": lap["wall_s"],
                             "crashed": lap["crashed"], "wrong": lap["wrong_prices_written"],
                             "cache_entries": len(scraper.cache), "compact_cache": compact.cache_info().currsize})
            if soak:
                rss = [lap["rss_after_gc_mb"] for lap in soak if lap["rss_after_gc_mb"]]
                report["soak"] = {"laps": soak, "rss_first_mb": rss[0] if rss else None,
                                  "rss_last_mb": rss[-1] if rss else None,
                                  "rss_growth_mb": round(rss[-1] - rss[0], 1) if rss else None}
            if shared is not None:
                shared.close()
        await scraper.aclose()
        report["memory"] = memory.summary()
        report["scraper"] = scraper.stats.snapshot()
        report["scraper"]["cache_entries"] = len(scraper.cache)
        report["scraper"]["cache_mb"] = round(scraper.cache.bytes / 1024 / 1024, 2)
        server = fetch_stats(next(iter(ports.values())))  # Tüm perakendeciler aynı süreçte
        report["server"] = {
            "requests_total": sum(server["requests"].values()),
            "peak_concurrent_per_host_max": max(server["peak_active"].values()),
        }
    conn = db.connect(db_path)
    report["db"] = db.integrity_report(conn)
    report["db"]["offers"] = conn.execute("SELECT COUNT(*) FROM offer").fetchone()[0]
    report["db"]["size_mb"] = round(db_path.stat().st_size / 1024 / 1024, 2)
    conn.close()
    report["rss_end_mb"] = rss_mb()
    if profiler:
        stream = io.StringIO()
        pstats.Stats(profiler, stream=stream).sort_stats("tottime").print_stats(args.profile_top)
        report["profile_tottime"] = stream.getvalue().splitlines()
        if args.profile_out:
            profiler.dump_stats(args.profile_out)
    tmp.cleanup()
    report["verdict"] = verdict(report, args)
    return report


def verdict(report: dict, args) -> dict:
    rounds = report["rounds"]
    checks = {
        "cokme_yok": all(r["crashed"] == 0 for r in rounds),
        "yanlis_fiyat_yazilmadi": all(r["wrong_prices_written"] == 0 for r in rounds),
        "en_dusuk_fiyat_dogru_100": all(r["best_price_exact_pct"] == 100.0 for r in rounds),
        "satici_sayisi_dogru_100": all(r["seller_count_exact_pct"] == 100.0 for r in rounds),
        "site_basi_eszamanlilik_siniri": report["server"]["peak_concurrent_per_host_max"] <= args.per_host,
        "genel_eszamanlilik_siniri": report["scraper"]["peak_inflight"] <= args.global_concurrency,
        "db_butunluk": report["db"]["integrity"] == "ok" and report["db"]["running_runs"] == 0
        and report["db"]["unfinished_sites"] == 0 and report["db"]["foreign_key_errors"] == 0,
        "onbellek_sicak_turda_ag_istegi_yok": rounds[1]["network_requests"] == 0,
    }
    if "soak" in report:
        laps = report["soak"]["laps"]
        checks["soak_cokme_ve_yanlis_yok"] = all(lap["crashed"] == 0 and lap["wrong"] == 0 for lap in laps)
        growth = report["soak"]["rss_growth_mb"]
        checks["soak_bellek_buyumesi<15MB"] = growth is None or growth < 15
    checks["gecti"] = all(checks.values())
    return checks


if __name__ == "__main__":
    # Windows konsolu (cp1252) Türkçe karakterlerde çökmesin.
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--refs", type=int, default=240)
    parser.add_argument("--retailers", type=int, default=12)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--global-concurrency", type=int, default=32)
    parser.add_argument("--per-host", type=int, default=4)
    parser.add_argument("--min-delay", type=float, default=0.002)
    parser.add_argument("--transport", choices=["stdlib", "default"], default="stdlib")
    parser.add_argument("--active", type=int, default=16,
                        help="Aynı anda yürütülen arama (0 = sınırsız; hepsi aynı anda gönderilir)")
    parser.add_argument("--soak", type=int, default=0, help="Sızıntı denetimi için ek önbelleksiz tur sayısı")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--conn-per-search", action="store_true", help="Eski davranış: arama başına bağlantı")
    parser.add_argument("--real-catalog", action="store_true",
                        help="Gerçek 104 bin adreslik katalog da yüklenir (sorgular büyük tabloda çalışır)")
    parser.add_argument("--no-tracemalloc", action="store_true")
    parser.add_argument("--profile-top", type=int, default=30)
    parser.add_argument("--profile-out")
    parser.add_argument("--out")
    arguments = parser.parse_args()
    result = asyncio.run(main(arguments))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if arguments.out:
        Path(arguments.out).parent.mkdir(parents=True, exist_ok=True)
        Path(arguments.out).write_text(text, encoding="utf-8")
    printable = {k: v for k, v in result.items() if k != "profile_tottime"}
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    if "profile_tottime" in result:
        print("\n".join(result["profile_tottime"][:60]))
    sys.exit(0 if result["verdict"]["gecti"] else 1)
