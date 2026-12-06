"""Arayüz: şablonlar FastAPI olmadan işlenir; HTTP rotaları FastAPI kuruluysa sınanır."""
import importlib.util
import re
import time
import unittest

from jinja2 import Environment, FileSystemLoader

from saat.core.productpage import parse_product
from saat.core.query import parse_query
from saat.core.sites import SITES
from saat.service import archive
from saat.storage import db
from saat.web.render import BASE, configure
from tests.helpers import DbTestCase
from tests.test_core import ERSA_PAGE

HAS_FASTAPI = all(importlib.util.find_spec(name) for name in ("fastapi", "httpx", "multipart"))


def environment() -> Environment:
    env = Environment(loader=FileSystemLoader(BASE / "templates"), autoescape=True)
    configure(env)
    return env


class TemplateTest(DbTestCase):
    def _seed(self, finished=True):
        with self.conn:
            search_id = db.get_or_create_search(self.conn, "casioga2100", "Casip GA-2100", "casio")
            run_id = db.start_run(self.conn, search_id, ["ersa", "kuzey"])
            db.add_offers(self.conn, run_id, "ersa", [parse_product(ERSA_PAGE, "https://x.test/casio-ga-2100rc-1adr")])
            db.add_offers(self.conn, run_id, "kuzey", [parse_product(ERSA_PAGE, "https://y.test/casio-ga-2100rc-1adr")])
            if finished:
                db.finish_run(self.conn, run_id)
        return search_id, run_id

    def test_research_page_renders_view_model(self):
        search_id, _ = self._seed()
        query = parse_query("Casip GA-2100")
        detail = archive.search_detail(self.conn, search_id, query.required)
        html = environment().get_template("research.html").render(**detail, query=query, active="archive")
        self.assertIn("Resmi distribütör", html)
        self.assertIn("9.936,05 ₺", html)
        self.assertIn("Resmi satıcı doğrulanmadı", html)
        self.assertIn("<strong>Casio</strong> olarak aradık", html)
        self.assertIn("Benzer saatler görmek ister misin", html)

    def test_running_search_hides_similar_question(self):
        search_id, _ = self._seed(finished=False)
        query = parse_query("Casip GA-2100")
        detail = archive.search_detail(self.conn, search_id, query.required)
        html = environment().get_template("_results.html").render(**detail, query=query)
        self.assertNotIn("Benzer saatler görmek ister misin", html)
        self.assertIn('hx-trigger="every 1s"', html)

    def test_home_archive_and_sellers_render(self):
        self._seed()
        env = environment()
        entries = archive.archive_entries(self.conn)
        self.assertIn("Casip GA-2100", env.get_template("home.html").render(
            recent=entries, total=1, site_count=len(SITES), active="home"))
        env.get_template("archive.html").render(entries=entries, active="archive")
        self.assertIn("Ersa Saat", env.get_template("sellers.html").render(sites=SITES, state={}, active="sellers"))

    def test_both_themes_define_the_same_colors(self):
        css = (BASE / "static" / "style.css").read_text(encoding="utf-8")
        blocks = re.findall(r"(?s)(?:^|\n):root[^{]*\{(.*?)\n\s*\}", css)
        names = [set(re.findall(r"(--[\w-]+):\s*(?:#|rgb|0 |none|block)", block)) for block in blocks]
        self.assertEqual(len(names), 2)
        self.assertEqual(names[0], names[1])
        self.assertNotIn("#ffffff", css.lower())


@unittest.skipUnless(HAS_FASTAPI, "FastAPI/httpx kurulu değil (Windows sanal ortamında çalışır)")
class RouteTest(DbTestCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from saat.web import app as web
        self.web = web
        self.client = TestClient(web.app, follow_redirects=False)

    def test_pages_render_and_404(self):
        with self.conn:
            search_id = db.get_or_create_search(self.conn, "casioga2100", "Casip GA-2100", "casio")
            run_id = db.start_run(self.conn, search_id, ["ersa"])
            db.add_offers(self.conn, run_id, "ersa", [parse_product(ERSA_PAGE, "https://x.test/casio-ga-2100rc-1adr")])
            db.finish_run(self.conn, run_id)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn("9.936,05 ₺", self.client.get(f"/arastirma/{search_id}").text)
        self.assertEqual(self.client.get("/arastirma/9999").status_code, 404)

    def test_catalog_status_disappears_when_ready(self):
        self.assertIn("hazırlanıyor", self.client.get("/katalog-durumu").text)
        with self.conn:
            self.conn.executemany("INSERT INTO catalog_state (site, refreshed_at) VALUES (?, 1)",
                                  [(site.key,) for site in SITES])
        self.assertNotIn("hazırlanıyor", self.client.get("/katalog-durumu").text)

    def test_desktop_server_starts_on_free_port_and_stops(self):
        import httpx

        from saat import desktop
        from saat.storage import catalog_repo

        async def no_preload(app):
            return None

        originals = (self.web._refresh_catalogs, catalog_repo.seed_from_bundle)
        self.web._refresh_catalogs, catalog_repo.seed_from_bundle = no_preload, lambda conn: None
        try:
            server, thread, url = desktop.start_server()
            try:
                response = httpx.get(url + "/", timeout=10)
                self.assertEqual(response.status_code, 200)
                self.assertIn("Saat Karşılaştırma", response.text)
                self.assertFalse(url.endswith(":0"))
            finally:
                desktop.stop_server(server, thread)
        finally:
            self.web._refresh_catalogs, catalog_repo.seed_from_bundle = originals
        self.assertFalse(thread.is_alive())

    def test_delete_requires_same_origin(self):
        with self.conn:
            search_id = db.get_or_create_search(self.conn, "k", "Casio GA-2100", "casio")
        refused = self.client.post(f"/arastirma/{search_id}/sil", headers={"origin": "https://kotu-site.example"})
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(self.client.post(f"/arastirma/{search_id}/sil", headers={"hx-request": "true"}).status_code, 200)
        self.assertEqual(archive.archive_entries(self.conn), [])

    def test_theme_choice_is_saved(self):
        self.assertEqual(self.client.post("/tema", data={"tema": "dark"}).status_code, 204)
        self.assertIn('data-theme="dark"', self.client.get("/").text)
        self.assertEqual(self.client.post("/tema", data={"tema": "mor"}).status_code, 400)

    def test_search_route_starts_background_run(self):
        from saat.service import search
        from saat.storage import catalog_repo

        async def fake_run_search(conn, scraper, run_id, query, sites=(), use_cache=True, settings=None, gate=None):
            with conn:
                db.finish_run(conn, run_id)

        async def no_preload(app):
            return None

        originals = (search.run_search, self.web._refresh_catalogs, catalog_repo.seed_from_bundle)
        search.run_search, self.web._refresh_catalogs = fake_run_search, no_preload
        catalog_repo.seed_from_bundle = lambda conn: None
        try:
            from fastapi.testclient import TestClient
            with TestClient(self.web.app, follow_redirects=False) as client:
                first = client.post("/ara", data={"q": "Casio GA-2100"})
                self.assertEqual(first.headers["location"], "/arastirma/1")
                self.assertEqual(client.post("/ara", data={"q": "   "}).headers["location"], "/")
                for _ in range(50):
                    if not self.conn.execute("SELECT 1 FROM run WHERE status='running'").fetchone():
                        break
                    time.sleep(0.02)
        finally:
            search.run_search, self.web._refresh_catalogs, catalog_repo.seed_from_bundle = originals
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM run WHERE status='done'").fetchone()[0], 1)

    def test_crashed_background_run_is_marked_error(self):
        from saat.service import search
        from saat.storage import catalog_repo

        async def fake_run_search(conn, scraper, run_id, query, sites=(), use_cache=True, settings=None, gate=None):
            raise RuntimeError("beklenmeyen hata")

        async def no_preload(app):
            return None

        originals = (search.run_search, self.web._refresh_catalogs, catalog_repo.seed_from_bundle)
        search.run_search, self.web._refresh_catalogs = fake_run_search, no_preload
        catalog_repo.seed_from_bundle = lambda conn: None
        try:
            from fastapi.testclient import TestClient
            with TestClient(self.web.app, follow_redirects=False) as client:
                first = client.post("/ara", data={"q": "Casio GA-2100"})
                self.assertEqual(first.headers["location"], "/arastirma/1")
                for _ in range(50):
                    if not self.conn.execute("SELECT 1 FROM run WHERE status='running'").fetchone():
                        break
                    time.sleep(0.02)
        finally:
            search.run_search, self.web._refresh_catalogs, catalog_repo.seed_from_bundle = originals
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM run WHERE status='error'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
