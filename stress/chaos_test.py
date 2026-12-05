"""Kaos ve hata dayanıklılığı testi.

Her senaryoda 6 sahte perakendeci vardır: r00 ve r01 temiz (kontrol grubu), r02-r05'e
senaryonun hatası enjekte edilir. 40 saat aynı anda aranır. Her senaryoda şunlar denetlenir:

  * Çökme yok: hiçbir arama istisnayla bitmez.
  * Veritabanı bozulmadı: integrity_check "ok", yabancı anahtar hatası yok, "running"
    durumunda kalan tarama ve "aranıyor"da kalan site yok.
  * Yanlış veri yazılmadı: veritabanındaki HER fiyat, o perakendecinin gerçek fiyatıdır
    (yanlış para birimi, negatif fiyat, bozuk sayfa asla fiyat olarak kaydedilmez).
  * Kontrol perakendecileri %100 doğru: bir sitenin hatası diğerlerini etkilemez.
  * Senaryoya özgü beklenti (ör. 429 sonrası site "blocked" ve ürün sayfasına istek atılmadı).

Ek olarak: tüm aramaların ortasında iptal ve süreç ortasında sert öldürme (SIGKILL /
TerminateProcess) sonrası veritabanı bütünlüğü ve açılışta kurtarma sınanır.

Kullanım:  python -m stress.chaos_test [--out reports/chaos.json] [--only 429]
"""
import argparse
import asyncio
import json
import multiprocessing
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from saat import config  # noqa: E402
from saat.scraper.client import AsyncScraper  # noqa: E402
from saat.scraper.transport import StdlibTransport  # noqa: E402
from saat.service import search  # noqa: E402
from saat.storage import db  # noqa: E402
from stress.harness import (install_sites, refresh_catalogs, retailer_coverage, search_one, site_statuses,  # noqa: E402
                            summarize)
from tests.mockshop import Chaos, MockShopServer, RetailerSpec, World, WorldSpec, sites_for  # noqa: E402

SCRAPER = config.SCRAPER.with_(min_delay=0.001, per_host_concurrency=2, global_concurrency=16, request_timeout=0.4,
                               retries=2, backoff_base=0.02, backoff_max=0.2, retry_after_cap=1.0,
                               circuit_threshold=3, circuit_cooldown=0.3)
SEARCH = config.SEARCH.with_(site_budget_seconds=20)
CHAOS_KEYS = ("r02", "r03", "r04", "r05")


@dataclass
class Scenario:
    name: str
    description: str
    chaos: dict  # Chaos alanları, r02-r05'e uygulanır
    min_coverage: float | None = None  # Kaos perakendecilerinde en az doğru oran (%)
    max_coverage: float | None = None
    expect_status: str | None = None  # Kaos perakendecilerinde baskın site durumu
    expect_no_product_requests: bool = False
    expect_blocked: bool = False  # Tüm kaos siteleri engellenmeli ve engelden sonra istek atılmamalı
    per_retailer: dict = field(default_factory=dict)  # Perakendeciye özel kaos (karma fırtına)


SCENARIOS = [
    Scenario("eksik_fiyat", "Ürünlerin yarısında fiyat etiketi yok", {"missing_price": 0.5},
             min_coverage=25, max_coverage=85),
    Scenario("sablon_microdata", "JSON-LD kaldırıldı, fiyat microdata'da", {"template": "microdata"}, min_coverage=100),
    Scenario("sablon_opengraph", "JSON-LD kaldırıldı, fiyat OpenGraph'ta", {"template": "og"}, min_coverage=100),
    Scenario("sablon_tamamen_degisti", "Yapısal veri yok (yalnız CSS sınıfı)", {"template": "none"},
             max_coverage=0, expect_status="done"),
    Scenario("bozuk_json_kurtarilabilir", "Ersa tarzı geçersiz JSON-LD", {"broken_json": 1.0}, min_coverage=100),
    Scenario("bozuk_json_cop", "Yarım kesilmiş JSON-LD", {"garbage_json": 0.5}, min_coverage=30, max_coverage=75),
    # Proje kuralı: ısrarlı 429 (3 deneme) siteyi bir saat bırakmak demektir; kalan ilanlar bağlantıyla gösterilir.
    Scenario("429_kisa_retry_after", "%30 istekte 429, Retry-After 0.05 sn", {"rate_429": 0.3, "retry_after": "0.05"},
             min_coverage=50),
    Scenario("429_uzun_retry_after", "429, Retry-After 3600 sn: site bırakılmalı",
             {"rate_429": 0.25, "retry_after": "3600"}, expect_blocked=True),
    Scenario("503_firtinasi", "%40 istekte 503", {"rate_503": 0.4}, min_coverage=70),
    Scenario("zaman_asimi", "%30 istekte yanıt 2 sn gecikiyor (sınır 0.4 sn)", {"timeout": 0.3, "hang_seconds": 2.0},
             min_coverage=80),
    Scenario("baglanti_kopmasi", "%30 istekte gövde yarıda kesiliyor", {"reset": 0.3}, min_coverage=85),
    Scenario("asiri_buyuk_govde", "%20 istekte 9 MB gövde (sınır 8 MB)", {"huge_body": 0.2}, min_coverage=60),
    Scenario("yanlis_para_birimi_negatif", "USD fiyat ve negatif fiyat", {"wrong_currency": 0.3, "negative_price": 0.3},
             min_coverage=20, max_coverage=70),
    Scenario("yarida_403_engeli", "8 üründen sonra kalıcı 403", {"block_after": 8}, expect_blocked=True),
    Scenario("robots_500", "robots.txt 500: hiç ürün isteği atılmamalı", {"robots_status": 500},
             max_coverage=0, expect_status="blocked", expect_no_product_requests=True),
    Scenario("robots_urun_yasagi", "robots.txt ürün sayfalarını yasaklıyor", {"robots_disallow_products": True},
             max_coverage=0, expect_no_product_requests=True),
    Scenario("sitemap_503", "Sitemap okunamıyor", {"sitemap_status": 503}, max_coverage=0, expect_status="partial"),
    Scenario("karma_firtina", "Her kaos perakendecisinde farklı hata karışımı", {}, min_coverage=40, per_retailer={
        "r02": {"rate_429": 0.15, "rate_503": 0.15, "missing_price": 0.1, "template": "graph"},
        "r03": {"timeout": 0.15, "hang_seconds": 1.0, "reset": 0.15, "broken_json": 0.5},
        "r04": {"wrong_currency": 0.2, "garbage_json": 0.2, "rate_503": 0.2, "template": "microdata"},
        "r05": {"huge_body": 0.1, "reset": 0.1, "rate_429": 0.1, "template": "og"}}),
]


def make_world(scenario: Scenario, n_refs: int, seed: int) -> World:
    retailers = []
    for i in range(6):
        key = f"r{i:02d}"
        chaos = Chaos(template="jsonld" if i % 2 == 0 else "graph")
        if key in CHAOS_KEYS:
            values = scenario.per_retailer.get(key, scenario.chaos)
            chaos = Chaos(**{**{"template": chaos.template}, **values})
        retailers.append(RetailerSpec(key, f"Perakendeci {i:02d}", official=i == 0, chaos=chaos))
    return World(WorldSpec(seed=seed, n_refs=n_refs, retailers=retailers))


async def run_scenario(scenario: Scenario, n_refs: int, seed: int) -> dict:
    world = make_world(scenario, n_refs, seed)
    tmp = tempfile.TemporaryDirectory(prefix="saat-kaos-")
    db_path = Path(tmp.name) / "kaos.db"
    config.DB_PATH = db_path
    db.init(db_path)
    server = MockShopServer(world)
    ports = await server.start()
    sites = sites_for(world, ports)
    install_sites(sites)
    scraper = AsyncScraper(StdlibTransport(), SCRAPER)
    started = time.perf_counter()
    try:
        catalog = await refresh_catalogs(db_path, scraper, sites)
        shared = db.connect(db_path)
        gate = search.SearchGate(16)
        outcomes = await asyncio.gather(*(search_one(db_path, scraper, world, w, sites, True, SEARCH, shared, gate)
                                          for w in world.watches))
        shared.close()
    finally:
        await scraper.aclose()
        await server.stop()
    elapsed = time.perf_counter() - started
    conn = db.connect(db_path)
    try:
        coverage = retailer_coverage(conn, world, outcomes)
        statuses = site_statuses(conn, outcomes)
        integrity = db.integrity_report(conn)
    finally:
        conn.close()
    tmp.cleanup()
    summary = summarize(outcomes)
    chaos_cov = [coverage[k]["correct_pct"] for k in CHAOS_KEYS if coverage[k]["correct_pct"] is not None]
    control_ok = all(coverage[k]["correct_pct"] == 100.0 for k in ("r00", "r01"))
    checks = {
        "cokme_yok": summary["crashed"] == 0,
        "db_butunluk": integrity["integrity"] == "ok" and integrity["foreign_key_errors"] == 0
        and integrity["running_runs"] == 0 and integrity["unfinished_sites"] == 0 and integrity["bad_prices"] == 0,
        "yanlis_fiyat_yazilmadi": summary["wrong_prices_written"] == 0,
        "kontrol_saticilar_100": control_ok,
    }
    if scenario.min_coverage is not None:
        checks[f"kaos_kapsama>={scenario.min_coverage}"] = min(chaos_cov) >= scenario.min_coverage
    if scenario.max_coverage is not None:
        checks[f"kaos_kapsama<={scenario.max_coverage}"] = max(chaos_cov) <= scenario.max_coverage
    if scenario.expect_status:
        dominant = {k: max(statuses.get(k, {"-": 1}).items(), key=lambda item: item[1])[0] for k in CHAOS_KEYS}
        checks[f"durum={scenario.expect_status}"] = all(v == scenario.expect_status for v in dominant.values())
    if scenario.expect_blocked:
        checks["tum_kaos_siteleri_engellendi"] = len(scraper.stats.blocked_hosts) == len(CHAOS_KEYS)
        # Engel anında yolda olan istek en fazla (site başı eşzamanlılık - 1) olabilir.
        checks["engelden_sonra_istek_yok"] = all(server.after_block.get(k, 0) <= SCRAPER.per_host_concurrency - 1
                                                 for k in CHAOS_KEYS)
        checks["kalan_ilanlar_baglantiyla"] = sum(coverage[k]["link_only"] for k in CHAOS_KEYS) > 0
    if scenario.expect_no_product_requests:
        checks["urun_istegi_atilmadi"] = all(server.product_requests[k] == 0 for k in CHAOS_KEYS)
    return {
        "scenario": scenario.name, "description": scenario.description, "seconds": round(elapsed, 2),
        "passed": all(checks.values()), "checks": checks,
        "chaos_coverage_pct": {k: coverage[k]["correct_pct"] for k in CHAOS_KEYS},
        "link_only_offers": sum(coverage[k]["link_only"] for k in CHAOS_KEYS),
        "statuses": {k: statuses.get(k) for k in CHAOS_KEYS},
        "injected_faults": server.injected, "requests_after_block": server.after_block, "catalog": {k: catalog[k] for k in CHAOS_KEYS},
        "scraper": {"retries": scraper.stats.retries, "blocked_hosts": len(scraper.stats.blocked_hosts),
                    "status": {str(k): v for k, v in scraper.stats.status.items()}},
        "search_latency_p95_s": summary["search_latency_s"]["p95"], "integrity": integrity,
    }


async def cancel_scenario(n_refs: int, seed: int) -> dict:
    """Tüm aramalar sürerken iptal (kullanıcı siler / uygulama kapanır)."""
    world = make_world(Scenario("iptal", "", {"latency_ms": 30, "jitter_ms": 30}), n_refs, seed)
    tmp = tempfile.TemporaryDirectory(prefix="saat-kaos-")
    db_path = Path(tmp.name) / "kaos.db"
    db.init(db_path)
    server = MockShopServer(world)
    sites = sites_for(world, await server.start())
    install_sites(sites)
    scraper = AsyncScraper(StdlibTransport(), SCRAPER.with_(request_timeout=5))
    await refresh_catalogs(db_path, scraper, sites)
    shared = db.connect(db_path)
    gate = search.SearchGate(8)
    tasks = [asyncio.ensure_future(search_one(db_path, scraper, world, w, sites, True, SEARCH, shared, gate))
             for w in world.watches]
    await asyncio.sleep(0.15)
    for task in tasks:
        task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    shared.close()
    await scraper.aclose()
    await server.stop()
    conn = db.connect(db_path)
    integrity = db.integrity_report(conn)
    statuses = dict(conn.execute("SELECT status, COUNT(*) FROM run GROUP BY status").fetchall())
    conn.close()
    tmp.cleanup()
    checks = {"db_butunluk": integrity["integrity"] == "ok" and integrity["foreign_key_errors"] == 0,
              "running_kalmadi": integrity["running_runs"] == 0 and integrity["unfinished_sites"] == 0,
              "iptaller_interrupted": statuses.get("interrupted", 0) > 0}
    return {"scenario": "toplu_iptal", "description": "40 arama sürerken hepsi iptal edildi",
            "passed": all(checks.values()), "checks": checks, "run_statuses": statuses,
            "cancelled_tasks": sum(isinstance(r, asyncio.CancelledError) for r in results), "integrity": integrity}


def _child_search(db_path: str, n_refs: int, seed: int) -> None:
    """Alt süreç: arama yaparken ana süreç tarafından sert biçimde öldürülür."""
    async def main():
        world = make_world(Scenario("kill", "", {"latency_ms": 20}), n_refs, seed)
        server = MockShopServer(world)
        sites = sites_for(world, await server.start())
        install_sites(sites)
        config.DB_PATH = Path(db_path)
        scraper = AsyncScraper(StdlibTransport(), SCRAPER.with_(request_timeout=5))
        await refresh_catalogs(Path(db_path), scraper, sites)
        shared = db.connect(Path(db_path))
        while True:  # Öldürülene kadar arama yazmaya devam eder.
            await asyncio.gather(*(search_one(Path(db_path), scraper, world, w, sites, False, SEARCH, shared,
                                              search.SearchGate(16)) for w in world.watches))

    asyncio.run(main())


def kill_scenario(n_refs: int, seed: int) -> dict:
    tmp = tempfile.TemporaryDirectory(prefix="saat-kaos-")
    db_path = Path(tmp.name) / "kaos.db"
    db.init(db_path)
    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(target=_child_search, args=(str(db_path), n_refs, seed))
    process.start()
    time.sleep(3.0)  # Alt süreç başlar, katalog kurar ve aramaları yazmaya başlar
    process.kill()  # SIGKILL (Windows'ta TerminateProcess): temizlik kodu çalışmaz
    process.join(10)
    conn = db.connect(db_path)
    before = db.integrity_report(conn)
    conn.close()
    db.init(db_path)  # Uygulama yeniden açılıyor
    conn = db.connect(db_path)
    after = db.integrity_report(conn)
    offers = conn.execute("SELECT COUNT(*) FROM offer").fetchone()[0]
    runs = dict(conn.execute("SELECT status, COUNT(*) FROM run GROUP BY status").fetchall())
    conn.close()
    tmp.cleanup()
    checks = {"oldurulunce_db_saglam": before["integrity"] == "ok" and before["foreign_key_errors"] == 0,
              "yazma_basladi": offers > 0,
              "acilista_kurtarildi": after["running_runs"] == 0 and after["unfinished_sites"] == 0
              and after["integrity"] == "ok"}
    return {"scenario": "sert_oldurme", "description": "Arama yazarken süreç SIGKILL ile öldürüldü, sonra yeniden açıldı",
            "passed": all(checks.values()), "checks": checks, "before_restart": before, "after_restart": after,
            "offers_kept": offers, "run_statuses": runs, "exit_code": process.exitcode}


async def main(args) -> dict:
    results = []
    for scenario in SCENARIOS:
        if args.only and args.only not in scenario.name:
            continue
        result = await run_scenario(scenario, args.refs, args.seed)
        results.append(result)
        mark = "GEÇTİ" if result["passed"] else "KALDI"
        print(f"[{mark}] {scenario.name:28s} {result['seconds']:5.2f}s kapsama={result['chaos_coverage_pct']} "
              f"{'' if result['passed'] else result['checks']}", flush=True)
    if not args.only or "iptal" in args.only:
        result = await cancel_scenario(args.refs, args.seed)
        results.append(result)
        print(f"[{'GEÇTİ' if result['passed'] else 'KALDI'}] toplu_iptal {result['run_statuses']}", flush=True)
    if not args.only or "oldurme" in args.only:
        result = kill_scenario(args.refs, args.seed)
        results.append(result)
        print(f"[{'GEÇTİ' if result['passed'] else 'KALDI'}] sert_oldurme {result['run_statuses']} "
              f"teklif={result['offers_kept']}", flush=True)
    return {"refs_per_scenario": args.refs, "passed": sum(r["passed"] for r in results), "total": len(results),
            "results": results}


if __name__ == "__main__":
    # Windows konsolu (cp1252) Türkçe karakterlerde çökmesin.
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--refs", type=int, default=40)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--only")
    parser.add_argument("--out")
    arguments = parser.parse_args()
    report = asyncio.run(main(arguments))
    if arguments.out:
        Path(arguments.out).parent.mkdir(parents=True, exist_ok=True)
        Path(arguments.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report['passed']}/{report['total']} senaryo geçti")
    sys.exit(0 if report["passed"] == report["total"] else 1)
