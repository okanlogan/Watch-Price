"""Depolama + arama akışı (eski `saat-karsilastirma` testlerinin yeni mimariye taşınmış hali)."""
import asyncio
import gzip
import json
import time
import unittest

from saat import config
from saat.core.productpage import parse_product
from saat.core.query import parse_query
from saat.core.sites import SELF_DECLARED, Site
from saat.scraper.transport import Response
from saat.service import archive, catalog_sync, search, similar
from saat.storage import catalog_repo, db
from tests.helpers import TEST_SITES, DbTestCase, host_of, path_of, product_page, scraper_for, shop_handler


def seed_catalog(conn, site, urls):
    catalog_repo.add_urls(conn, site, urls)


def seiko_handler(stock):
    """`stock`: slug -> (fiyat, stok durumu). Sitemap'te yalnızca bu ürünler vardır."""
    def handler(url):
        path = path_of(url)
        if path == "/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        if path == "/s.xml":
            locs = "".join(f"<url><loc>https://{host_of(url)}/{slug}</loc></url>" for slug in stock)
            return Response(200, f"<urlset>{locs}</urlset>")
        price, availability = stock[path.lstrip("/")]
        code = path.split("-")[1].upper()
        return Response(200, '<script type="application/ld+json">{"@type":"Product","name":"Seiko %s","sku":"%s",'
                             '"offers":{"price":"%s","priceCurrency":"TRY","availability":"%s"}}</script>'
                        % (code, code, price, availability))
    return handler


class CatalogTest(DbTestCase):
    def test_find_urls_requires_all_words_and_brand(self):
        seed_catalog(self.conn, "a", ["https://x.test/casio-ga-2100-1adr-kol-saati", "https://x.test/casio-ga-2200-1adr-kol-saati",
                                      "https://x.test/tissot-ga-2100", "https://x.test/ga-2100-ozel"])
        urls = catalog_repo.find_urls(self.conn, "a", parse_query("Casio GA-2100"))
        self.assertEqual(urls, ["https://x.test/ga-2100-ozel", "https://x.test/casio-ga-2100-1adr-kol-saati"])

    def test_site_without_listed_sitemaps_uses_robots(self):
        site = Site(key="r", name="R", home="https://r.test", product_sitemaps=(), default_tier=SELF_DECLARED,
                    default_note="", url_must_contain="/urun/")

        def handler(url):
            if path_of(url) == "/robots.txt":
                return Response(200, "User-agent: *\nAllow: /\nSitemap: https://r.test/i.xml\n")
            if path_of(url) == "/i.xml":
                return Response(200, "<sitemapindex><sitemap><loc>https://r.test/a.xml</loc></sitemap></sitemapindex>")
            return Response(200, "<urlset><url><loc>https://r.test/urun/casio-x</loc></url>"
                                 "<url><loc>https://r.test/hakkimizda</loc></url></urlset>")

        asyncio.run(catalog_sync.refresh_site(self.conn, scraper_for(handler), site))
        self.assertEqual([r["url"] for r in self.conn.execute("SELECT url FROM catalog_url")], ["https://r.test/urun/casio-x"])

    def test_suspiciously_small_sitemap_keeps_old_catalog(self):
        site = TEST_SITES[0]
        seed_catalog(self.conn, site.key, [f"https://a.test/casio-{i}" for i in range(10)])

        def handler(url):
            if path_of(url) == "/robots.txt":
                return Response(200, "User-agent: *\nAllow: /\n")
            return Response(200, "<urlset><url><loc>https://a.test/casio-1</loc></url></urlset>")

        result = asyncio.run(catalog_sync.refresh_site(self.conn, scraper_for(handler), site))
        self.assertEqual(result, "suspect")
        self.assertEqual(catalog_repo.url_count(self.conn, site.key), 10)
        self.assertTrue(catalog_repo.is_fresh(self.conn, site.key))  # Her aramada yeniden denenmez

    def test_suggestions_do_not_need_network(self):
        seed_catalog(self.conn, "a", ["https://x.test/casio-ga-2100rl-1adr-kol-saati-99"])
        self.assertEqual(catalog_repo.suggestions(self.conn, "ga21"), ["Casio GA-2100RL-1ADR"])
        self.assertEqual(catalog_repo.suggestions(self.conn, ""), [])

    def test_bundle_seeds_only_empty_sites(self):
        path = config.DB_PATH.parent / "k.json.gz"
        with self.conn:
            self.conn.execute("INSERT INTO catalog_url (site, url, compact) VALUES ('edip', 'https://e.test/casio-a', 'casioa')")
        catalog_repo.write_bundle(self.conn, path, extra={"konyali": ["https://k.test/longines-l37823987-kol-saati"]})
        with self.conn:
            self.conn.execute("DELETE FROM catalog_url WHERE site='edip'")
            self.conn.execute("INSERT INTO catalog_url (site, url, compact) VALUES ('edip', 'https://e.test/yeni', 'yeni')")
        catalog_repo.seed_from_bundle(self.conn, path)
        self.assertEqual([r["url"] for r in self.conn.execute("SELECT url FROM catalog_url WHERE site='edip'")],
                         ["https://e.test/yeni"])
        self.assertEqual(catalog_repo.find_urls(self.conn, "konyali", parse_query("L37823987")),
                         ["https://k.test/longines-l37823987-kol-saati"])

    def test_corrupt_bundle_is_ignored(self):
        path = config.DB_PATH.parent / "bozuk.json.gz"
        path.write_bytes(b"bu gzip degil")
        catalog_repo.seed_from_bundle(self.conn, path)
        with gzip.open(path, "wt") as stream:
            stream.write("{yarim json")
        catalog_repo.seed_from_bundle(self.conn, path)

    def test_index_and_scan_give_identical_results_on_real_catalog(self):
        from saat.core.sites import SITES
        from saat.storage import db as storage_db
        from stress.profile_hotspots import QUERIES
        catalog_repo.seed_from_bundle(self.conn)
        self.assertTrue(storage_db.has_fts(self.conn))

        def collect():
            out = []
            for text in QUERIES:
                query = parse_query(text)
                out.append(catalog_repo.suggestions(self.conn, text))
                out.append([catalog_repo.find_urls(self.conn, s.key, query) for s in SITES])
                out.append([catalog_repo.nearest_urls(self.conn, s.key, "seiko", "swr049") for s in SITES[:4]])
                out.append(catalog_repo.count_sellers(self.conn, query.words[0] if query.words else "casio"))
            return out

        with_index = collect()
        original = storage_db.has_fts
        storage_db.has_fts = lambda conn: False
        try:
            without_index = collect()
        finally:
            storage_db.has_fts = original
        self.assertEqual(with_index, without_index)
        self.assertTrue(any(with_index[1]))

    def test_real_bundle_loads(self):
        catalog_repo.seed_from_bundle(self.conn)
        self.assertGreater(self.conn.execute("SELECT COUNT(*) FROM catalog_url").fetchone()[0], 50_000)
        self.assertTrue(catalog_repo.suggestions(self.conn, "Casio GA-2100"))


class SearchFlowTest(DbTestCase):
    def setUp(self):
        super().setUp()
        self.use_sites(TEST_SITES)

    def test_lists_every_seller_and_marks_official_price_separately(self):
        search_id, query = self.run_query("Casio GA-2100", shop_handler(), TEST_SITES)
        detail = archive.search_detail(self.conn, search_id, query.words)
        self.assertFalse(detail["running"])
        self.assertEqual([s["status"] for s in detail["sites"]], ["done", "done"])
        product = detail["products"][0]
        self.assertEqual((product.reference, product.seller_count), ("GA21001ADR", 2))
        self.assertEqual((product.best.site, product.best_kurus), ("Marka", 9000))
        self.assertEqual((product.best_official.site, product.best_official.price_kurus), ("Konyalı", 10000))

    def test_blocked_site_is_listed_with_link_but_no_price(self):
        shop = shop_handler()

        def handler(url):
            if host_of(url) == "a.test" and path_of(url) not in ("/robots.txt", "/s.xml"):
                return Response(403)
            return shop(url)

        search_id, query = self.run_query("Casio GA-2100", handler, TEST_SITES)
        detail = archive.search_detail(self.conn, search_id, query.words)
        self.assertEqual(detail["sites"][0]["status"], "blocked")
        linked = [o for o in detail["products"][0].offers if o.site == "Konyalı"]
        self.assertTrue(linked and all(o.price_kurus is None for o in linked))
        self.assertEqual(detail["products"][0].best.site, "Marka")

    def test_link_only_needs_a_code(self):
        self.assertIsNone(search.link_only_page("https://a.test/tissot-erkek-saatleri", parse_query("Tissot PRX")))
        self.assertIsNotNone(search.link_only_page("https://a.test/seiko-swr049p1", parse_query("Seiko SWR049")))

    def test_second_search_reads_pages_from_cache_until_refresh(self):
        page_requests = []
        shop = shop_handler()

        def handler(url):
            if path_of(url) not in ("/robots.txt", "/s.xml"):
                page_requests.append(url)
            return shop(url)

        self.run_query("Casio GA-2100", handler, TEST_SITES)
        first = len(page_requests)
        self.assertTrue(first)
        self.run_query("casio ga-2100", handler, TEST_SITES)
        self.assertEqual(len(page_requests), first)
        self.run_query("casio ga-2100", handler, TEST_SITES, use_cache=False)
        self.assertEqual(len(page_requests), first * 2)

    def test_search_uses_existing_catalog_without_waiting_for_refresh(self):
        self.run_query("Casio GA-2100", shop_handler(), TEST_SITES)
        self.conn.execute("UPDATE catalog_state SET refreshed_at=?", (time.time() - 10 * config.CATALOG_TTL_SECONDS,))
        self.conn.commit()
        sitemap_requests = []
        shop = shop_handler()

        def handler(url):
            if path_of(url) == "/s.xml":
                sitemap_requests.append(url)
            return shop(url)

        self.run_query("Casio GA-2100", handler, TEST_SITES)
        self.assertEqual(sitemap_requests, [])

    def test_nearest_model_shown_when_target_missing(self):
        handler = seiko_handler({"seiko-swr052p1-kol-saati": ("9000.00", "InStock"),
                                 "seiko-swr060p1-kol-saati": ("9500.00", "OutOfStock"),
                                 "seiko-srpd51k1-kol-saati": ("20000.00", "InStock"),
                                 "casio-swr049x-kol-saati": ("100.00", "InStock")})
        search_id, query = self.run_query("Seiko Essentials SWR049", handler, TEST_SITES)
        detail = archive.search_detail(self.conn, search_id, query.required)
        self.assertEqual(detail["products"], [])
        self.assertEqual([p.reference for p in detail["nearest"]], ["SWR052P1"])
        self.assertIsNone(archive.archive_entries(self.conn)[0]["best_kurus"])
        self.assertTrue(any("kosovalisaat.com" in l["url"] and "SWR049" in l["url"] for l in detail["manual_links"]))

    def test_out_of_stock_target_is_still_shown_with_nearest_below(self):
        handler = seiko_handler({"seiko-swr049p1-kol-saati": ("8000.00", "OutOfStock"),
                                 "seiko-swr052p1-kol-saati": ("9000.00", "InStock")})
        search_id, query = self.run_query("Seiko SWR049", handler, TEST_SITES)
        detail = archive.search_detail(self.conn, search_id, query.required)
        self.assertEqual([p.reference for p in detail["products"]], ["SWR049P1"])
        self.assertFalse(detail["target_available"])
        self.assertEqual([p.reference for p in detail["nearest"]], ["SWR052P1"])

    def test_old_archive_is_upgraded_without_losing_offers(self):
        path = config.DB_PATH.parent / "eski.db"
        conn = db.connect(path)
        conn.executescript(db.SCHEMA.replace("    nearest INTEGER NOT NULL DEFAULT 0,\n", ""))
        conn.execute("INSERT INTO search (id, key, query, created_at, updated_at) VALUES (1,'k','q','t','t')")
        conn.execute("INSERT INTO run (id, search_id, started_at, status) VALUES (1,1,'t','running')")
        conn.execute("INSERT INTO offer (run_id, site, url, title, price_kurus, availability, fetched_at) "
                     "VALUES (1,'edip','u','t',100,'in_stock','t')")
        conn.commit()
        conn.close()
        db.init(path)
        db.init(path)  # İkinci çalıştırma da sorunsuz olmalı.
        conn = db.connect(path)
        self.assertEqual(conn.execute("SELECT nearest FROM offer").fetchone()["nearest"], 0)
        self.assertEqual(conn.execute("SELECT status FROM run").fetchone()["status"], "interrupted")
        self.assertEqual(db.integrity_report(conn)["integrity"], "ok")
        conn.close()

    def test_repeating_a_search_adds_a_run_and_shows_price_change(self):
        first, query = self.run_query("Casio GA-2100", shop_handler("100.00"), TEST_SITES)
        second, _ = self.run_query("casio ga-2100", shop_handler("80.00"), TEST_SITES, use_cache=False)
        self.assertEqual(first, second)
        detail = archive.search_detail(self.conn, first, query.words)
        self.assertEqual(detail["run_count"], 2)
        offer = next(o for o in detail["products"][0].offers if o.site == "Konyalı")
        self.assertEqual((offer.price_kurus, offer.previous_kurus), (8000, 10000))

    def test_failed_rerun_still_shows_last_results(self):
        first, query = self.run_query("Casio GA-2100", shop_handler(), TEST_SITES)
        self.run_query("Casio GA-2100", lambda url: Response(403), TEST_SITES, use_cache=False)
        detail = archive.search_detail(self.conn, first, query.words)
        self.assertNotEqual(detail["run"]["id"], detail["shown_run"]["id"])
        self.assertEqual(detail["products"][0].best_kurus, 9000)

    def test_unresponsive_site_is_abandoned_without_stopping_others(self):
        page_calls = []
        shop = shop_handler()

        def handler(url):
            if host_of(url) == "a.test" and path_of(url) not in ("/robots.txt", "/s.xml"):
                page_calls.append(path_of(url))
                return Response(503)
            return shop(url)

        first, query = self.run_query("GA-2100", handler, TEST_SITES, retries=1)
        detail = archive.search_detail(self.conn, first, query.words)
        self.assertEqual({s["name"]: s["status"] for s in detail["sites"]}, {"Konyalı": "partial", "Marka": "done"})
        self.assertEqual(len(set(page_calls)), config.SEARCH.max_consecutive_failures)
        self.assertEqual(len(page_calls), config.SEARCH.max_consecutive_failures * 2)  # 1 ek deneme
        self.assertFalse(detail["running"])
        self.assertTrue(detail["products"])

    def test_blocked_catalog_is_reported_as_no_access(self):
        shop = shop_handler()

        def handler(url):
            if host_of(url) == "a.test" and path_of(url) == "/s.xml":
                return Response(403)
            return shop(url)

        first, query = self.run_query("GA-2100", handler, TEST_SITES)
        detail = archive.search_detail(self.conn, first, query.words)
        self.assertEqual([s["status"] for s in detail["sites"]], ["blocked", "done"])

    def test_interrupted_runs_are_closed_on_startup(self):
        with self.conn:
            search_id = db.get_or_create_search(self.conn, "k", "k", None)
            run_id = db.start_run(self.conn, search_id, ["konyali"])
        db.init()
        self.assertEqual(self.conn.execute("SELECT status FROM run WHERE id=?", (run_id,)).fetchone()["status"],
                         "interrupted")

    def test_cancelled_search_is_closed_and_keeps_what_was_read(self):
        async def slow(url):
            return shop_handler()(url)

        query = parse_query("Casio GA-2100")
        with self.conn:
            search_id = db.get_or_create_search(self.conn, query.key, query.raw, query.brand)
            run_id = db.start_run(self.conn, search_id, [s.key for s in TEST_SITES])

        async def scenario():
            from saat.scraper.client import AsyncScraper
            from saat.scraper.transport import FakeTransport
            from tests.helpers import FAST

            async def handler(url, headers):
                if path_of(url) not in ("/robots.txt", "/s.xml"):
                    await asyncio.sleep(10)
                return shop_handler()(url)

            scraper = AsyncScraper(FakeTransport(handler), FAST.with_(request_timeout=30))
            task = asyncio.ensure_future(search.run_search(self.conn, scraper, run_id, query, TEST_SITES))
            await asyncio.sleep(0.2)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        self.assertEqual(self.conn.execute("SELECT status FROM run WHERE id=?", (run_id,)).fetchone()["status"],
                         "interrupted")
        report = db.integrity_report(self.conn)
        self.assertEqual((report["running_runs"], report["unfinished_sites"]), (0, 0))

    def test_new_search_keeps_old_ones_and_delete_removes_only_one(self):
        first, _ = self.run_query("Casio GA-2100", shop_handler(), TEST_SITES)
        second, _ = self.run_query("Casio GA-2100-1ADR", shop_handler(), TEST_SITES)
        self.assertEqual({e["id"] for e in archive.archive_entries(self.conn)}, {first, second})
        self.assertTrue(all(e["best_kurus"] == 9000 for e in archive.archive_entries(self.conn)))
        with self.conn:
            db.delete_search(self.conn, first)
        self.assertEqual([e["id"] for e in archive.archive_entries(self.conn)], [second])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM run WHERE search_id=?", (first,)).fetchone()[0], 0)

    def test_offer_without_code_joins_product_named_in_its_title(self):
        page = lambda url, title, ref, price: parse_product(product_page(title, ref, price), url)  # noqa: E731
        with self.conn:
            search_id = db.get_or_create_search(self.conn, "seikosrpd51k1", "Seiko SRPD51K1", "seiko")
            run_id = db.start_run(self.conn, search_id, ["konyali", "marka"])
            db.add_offers(self.conn, run_id, "marka", [page("https://b.test/a", "SEIKO SRPD51K1 Erkek", "SRPD51K1", "21995.00")])
            db.add_offers(self.conn, run_id, "konyali", [page("https://a.test/b", "Seiko 5 Sport Erkek", "", "21995.00")])
        # İkinci ilanın kodu yok, başlığında da yok: ayrı ürün kalır; adresinde varsa birleşir.
        with self.conn:
            db.add_offers(self.conn, run_id, "konyali", [page("https://a.test/seiko-srpd51k1", "Seiko 5 Sport", "", "21995.00")])
        products = archive.build_products(self.conn, run_id, None, ["srpd51k1"])
        self.assertEqual(products[0].reference, "SRPD51K1")
        self.assertEqual(products[0].seller_count, 2)

    def test_similar_watches_are_offered(self):
        seed_catalog(self.conn, "edip", ["https://e.test/longines-dolcevita-l5"])
        result = similar.find_similar(self.conn, "TANK MUST DE CARTIER", [])
        names = [item["name"] for item in result["items"]]
        self.assertIn("Seiko Essentials SWR049", names)
        self.assertEqual(names[0], "Longines DolceVita")
        self.assertIsNone(similar.find_similar(self.conn, "Bilinmeyen Saat", []))


class StorageIntegrityTest(DbTestCase):
    def test_schema_rejects_negative_prices_and_unknown_stock(self):
        import sqlite3
        with self.conn:
            search_id = db.get_or_create_search(self.conn, "k", "k", None)
            run_id = db.start_run(self.conn, search_id, ["a"])
        for price, availability in ((-1, "in_stock"), (5, "belki")):
            with self.assertRaises(sqlite3.IntegrityError), self.conn:
                self.conn.execute("INSERT INTO offer (run_id, site, url, title, price_kurus, availability, fetched_at)"
                                  " VALUES (?,?,?,?,?,?,?)", (run_id, "a", f"u{price}", "t", price, availability, "t"))

    def test_corrupt_page_cache_is_a_miss(self):
        with self.conn:
            self.conn.execute("INSERT INTO page_cache (url, fetched_at, data) VALUES ('u', ?, '{bozuk')", (time.time(),))
        self.assertIs(db.cached_page(self.conn, "u"), db.CACHE_MISS)
        self.assertEqual(json.loads(json.dumps({"ok": 1})), {"ok": 1})


if __name__ == "__main__":
    unittest.main()
