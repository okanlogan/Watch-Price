"""Uçtan uca: gerçek soketler üzerinden sahte perakendeciler, standart kütüphane taşıyıcısı,
katalog yenileme, arama, eşleştirme ve karşılaştırma."""
import asyncio

from saat.core.query import parse_query
from saat.scraper.client import AsyncScraper
from saat.scraper.transport import StdlibTransport
from saat.service import archive, catalog_sync, search
from saat.storage import catalog_repo, db
from tests.helpers import FAST, DbTestCase
from tests.mockshop import Chaos, MockShopServer, World, WorldSpec, default_retailers, sites_for


class EndToEndTest(DbTestCase):
    def test_prices_match_ground_truth_over_real_sockets(self):
        retailers = default_retailers(4, {"r03": Chaos(template="microdata")})
        world = World(WorldSpec(seed=3, n_refs=24, retailers=retailers))

        async def scenario():
            server = MockShopServer(world)
            ports = await server.start()
            sites = sites_for(world, ports)
            self.use_sites(sites)
            scraper = AsyncScraper(StdlibTransport(), FAST.with_(per_host_concurrency=2))
            try:
                results = await asyncio.gather(*(catalog_sync.refresh_site(self.conn, scraper, s) for s in sites))
                self.assertEqual(results, ["done"] * 4)
                checked = 0
                for watch in world.watches[:12]:
                    query = parse_query(f"{watch.brand} {watch.reference}")
                    with self.conn:
                        search_id = db.get_or_create_search(self.conn, query.key, query.raw, query.brand)
                        run_id = db.start_run(self.conn, search_id, [s.key for s in sites])
                    await search.run_search(self.conn, scraper, run_id, query, sites)
                    detail = archive.search_detail(self.conn, search_id, query.required)
                    truth = {k: v for (k, ref), v in world.stock.items() if ref == watch.ref_key}
                    in_stock = [price for price, availability in truth.values() if availability == "InStock"]
                    product = next((p for p in detail["products"] if p.reference == watch.ref_key), None)
                    if not truth:
                        continue
                    self.assertIsNotNone(product, watch)
                    self.assertEqual(product.seller_count, len(truth), watch)
                    self.assertEqual(product.best_kurus, min(in_stock) if in_stock else None, watch)
                    checked += 1
                self.assertGreater(checked, 6)
                self.assertTrue(all(peak <= 2 for peak in server.peak_active.values()), server.peak_active)
                self.assertGreater(catalog_repo.url_count(self.conn, "r00"), 5)
            finally:
                await scraper.aclose()
                await server.stop()

        asyncio.run(scenario())
        self.assertEqual(db.integrity_report(self.conn)["integrity"], "ok")
