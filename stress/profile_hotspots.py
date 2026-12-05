"""Sıcak noktaların mikro ölçümü (gerçek 104 bin adreslik katalogla).

Ölçülenler: yazarken öneri (her tuş vuruşu), site başına katalog araması, en yakın model,
arşiv sayfası (çok kayıtla), ürün sayfası ayrıştırma ve Türkçe katlama.

Kullanım:  python -m stress.profile_hotspots [--out reports/hotspots.json]
"""
import argparse
import json
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from saat import config  # noqa: E402
from saat.core.productpage import parse_product  # noqa: E402
from saat.core.query import parse_query  # noqa: E402
from saat.core.sites import SITES  # noqa: E402
from saat.core.textnorm import compact  # noqa: E402
from saat.service import archive  # noqa: E402
from saat.storage import catalog_repo, db  # noqa: E402
from tests.mockshop import Chaos, make_watches, product_html  # noqa: E402

QUERIES = ["Casio GA-2100", "ga21", "Tissot PRX", "Longines L37823987", "Seiko SRPD", "TANK-MUST-DE-CARTIER",
           "Casip MTP-B145D-7BVDF", "Rado R30019732", "Longines MASTER", "Seiko Essentials SWR049",
           "hamilton khaki", "g-shock", "T137.407.11.041.00", "edifice ecb", "citizen eco", "orient bambino",
           "seiko presage", "casio a158", "tissot seastar", "longines spirit"]


def timed(fn, repeat: int) -> dict:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - started)
    samples.sort()
    return {"calls": repeat, "mean_ms": round(sum(samples) / repeat * 1000, 3),
            "p95_ms": round(samples[int(0.95 * (repeat - 1))] * 1000, 3), "total_s": round(sum(samples), 3)}


def seed_archive(conn, searches: int, runs: int, offers: int) -> None:
    rng = random.Random(1)
    watches = make_watches(5, searches)
    with conn:
        for watch in watches:
            search_id = db.get_or_create_search(conn, compact(watch.reference), watch.title, watch.brand)
            for _ in range(runs):
                run_id = db.start_run(conn, search_id, [s.key for s in SITES])
                rows = [(run_id, SITES[i % len(SITES)].key, f"https://x{i}.test/{watch.slug}-{i}", watch.title,
                         watch.brand, watch.ref_key, None, rng.randint(1000, 10**7), "in_stock", db.now_iso(), 0)
                        for i in range(offers)]
                conn.executemany("INSERT INTO offer (run_id, site, url, title, brand, reference, gtin, price_kurus,"
                                 " availability, fetched_at, nearest) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
                db.finish_run(conn, run_id)


def main(args) -> dict:
    tmp = tempfile.TemporaryDirectory(prefix="saat-profil-")
    path = Path(tmp.name) / "p.db"
    config.DB_PATH = path
    db.init(path)
    conn = db.connect(path)
    started = time.perf_counter()
    catalog_repo.seed_from_bundle(conn)
    report = {"catalog_rows": conn.execute("SELECT COUNT(*) FROM catalog_url").fetchone()[0],
              "seed_s": round(time.perf_counter() - started, 3)}
    parsed = [parse_query(q) for q in QUERIES]

    report["suggestions_per_keystroke"] = timed(lambda: [catalog_repo.suggestions(conn, q) for q in QUERIES], 5)
    report["suggestions_per_keystroke"]["per_query_ms"] = round(
        report["suggestions_per_keystroke"]["mean_ms"] / len(QUERIES), 3)
    report["find_urls_all_sites"] = timed(
        lambda: [catalog_repo.find_urls(conn, s.key, q) for q in parsed for s in SITES], 3)
    report["find_urls_all_sites"]["per_query_ms"] = round(report["find_urls_all_sites"]["mean_ms"] / len(QUERIES), 3)
    report["nearest_urls"] = timed(lambda: [catalog_repo.nearest_urls(conn, s.key, "seiko", "swr049") for s in SITES], 3)
    report["count_sellers"] = timed(lambda: catalog_repo.count_sellers(conn, "dolcevita"), 10)

    seed_archive(conn, args.archive_searches, 3, 24)
    report["archive_page"] = timed(lambda: archive.archive_entries(conn), 3)
    report["archive_page"]["searches"] = args.archive_searches
    report["home_recent6"] = timed(lambda: archive.archive_entries(conn, limit=6), 10)
    first = conn.execute("SELECT id, query FROM search LIMIT 1").fetchone()
    report["research_detail"] = timed(
        lambda: archive.search_detail(conn, first["id"], parse_query(first["query"]).required), 20)

    watches = make_watches(9, 300)
    pages = [(product_html(w, w.base_kurus, "InStock", Chaos(template=t), random.Random(i)), w.slug)
             for i, w in enumerate(watches) for t in ("jsonld", "ersa", "microdata")]
    report["parse_product"] = timed(lambda: [parse_product(h, "https://x.test/" + s) for h, s in pages], 3)
    report["parse_product"]["per_page_us"] = round(report["parse_product"]["mean_ms"] / len(pages) * 1000, 1)
    words = [row["url"] for row in conn.execute("SELECT url FROM catalog_url LIMIT 20000")]
    report["compact_20k_urls"] = timed(lambda: [compact(w) for w in words], 3)
    conn.close()
    tmp.cleanup()
    return report


if __name__ == "__main__":
    # Windows konsolu (cp1252) Türkçe karakterlerde çökmesin.
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-searches", type=int, default=400)
    parser.add_argument("--out")
    arguments = parser.parse_args()
    result = main(arguments)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if arguments.out:
        Path(arguments.out).write_text(text, encoding="utf-8")
    print(text)
