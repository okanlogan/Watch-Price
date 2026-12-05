"""Testlerin ortak araçları. Testler yalnızca standart kütüphane `unittest` gerektirir."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from saat import config
from saat.core import sites as site_registry
from saat.core.query import parse_query
from saat.core.sites import BRAND_LISTED, SELF_DECLARED, Site
from saat.scraper.client import AsyncScraper
from saat.scraper.transport import FakeTransport, Response
from saat.service import search
from saat.storage import db

FAST = config.SCRAPER.with_(min_delay=0.0, backoff_base=0.001, backoff_max=0.01, request_timeout=2.0,
                            retry_after_cap=1.0, circuit_cooldown=0.5)


def scraper_for(handler, **settings) -> AsyncScraper:
    """`handler(url) -> Response` ile çalışan, beklemesiz istemci."""
    return AsyncScraper(FakeTransport(lambda url, headers: handler(url)), FAST.with_(**settings))


def path_of(url: str) -> str:
    return urlsplit(url).path


def host_of(url: str) -> str:
    return urlsplit(url).hostname


class DbTestCase(unittest.TestCase):
    """Her test kendi geçici veritabanını kullanır; gerçek arşive asla dokunulmaz."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = config.DB_PATH
        config.DB_PATH = Path(self._tmp.name) / "test.db"
        db.init()
        self.conn = db.connect()

    def tearDown(self) -> None:
        self.conn.close()
        config.DB_PATH = self._old
        self._tmp.cleanup()

    def use_sites(self, sites) -> None:
        old = (site_registry.SITES, site_registry.SITES_BY_KEY)
        site_registry.SITES, site_registry.SITES_BY_KEY = tuple(sites), {s.key: s for s in sites}
        self.addCleanup(lambda: setattr(site_registry, "SITES", old[0]) or setattr(site_registry, "SITES_BY_KEY", old[1]))

    def run_query(self, query_text, handler, sites, use_cache=True, **settings):
        query = parse_query(query_text)
        with self.conn:
            search_id = db.get_or_create_search(self.conn, query.key, query.raw, query.brand)
            run_id = db.start_run(self.conn, search_id, [s.key for s in sites])

        async def scenario():
            scraper = scraper_for(handler, **settings)
            await search.run_search(self.conn, scraper, run_id, query, sites, use_cache=use_cache)
            await scraper.aclose()

        asyncio.run(scenario())
        return search_id, query


TEST_SITES = (
    Site(key="konyali", name="Konyalı", home="https://a.test", product_sitemaps=("https://a.test/s.xml",),
         default_tier=BRAND_LISTED, default_note=""),
    Site(key="marka", name="Marka", home="https://b.test", product_sitemaps=("https://b.test/s.xml",),
         default_tier=SELF_DECLARED, default_note=""),
)


def product_page(name, sku, price, availability="InStock"):
    return ('<script type="application/ld+json">{"@type":"Product","name":"%s","sku":"%s",'
            '"offers":{"price":"%s","priceCurrency":"TRY","availability":"%s"}}</script>'
            % (name, sku, price, availability))


def shop_handler(price_a="100.00", price_b="90.00"):
    def handler(url):
        host, path = host_of(url), path_of(url)
        if path == "/robots.txt":
            return Response(200, "User-agent: *\nAllow: /\n")
        if path == "/s.xml":
            slug = "casio-ga-2100-1adr-kol-saati" if host == "a.test" else "saat-model-77"
            return Response(200, f"<urlset><url><loc>https://{host}/{slug}</loc></url>"
                                 f"<url><loc>https://{host}/ga2100-1adr</loc></url></urlset>")
        price = price_a if host == "a.test" else price_b
        return Response(200, product_page("Casio GA-2100-1ADR", "GA-2100-1ADR", price))
    return handler
