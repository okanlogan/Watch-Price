"""Ağ katmanı: robots.txt, önbellek, eşzamanlılık sınırları, yeniden deneme ve engel davranışı."""
import asyncio
import unittest

from saat.scraper.cache import TTLCache
from saat.scraper.client import AsyncScraper
from saat.scraper.errors import Blocked, FetchError, ResponseTooLarge, RobotsDenied
from saat.scraper.robots import RobotsRules
from saat.scraper.transport import FakeTransport, Response
from tests.helpers import FAST, path_of, scraper_for

UA = "SaatKarsilastirma/0.2"
ROBOTS_OK = Response(200, "User-agent: *\nAllow: /\n")


class RobotsTest(unittest.TestCase):
    def test_wildcards_longest_match_and_end_anchor(self):
        rules = RobotsRules.parse("""
User-agent: *
Disallow: /*?q=
Disallow: /arama
Allow: /arama/izinli
Disallow: /*.pdf$
Crawl-delay: 2
Sitemap: https://x.test/s.xml
""")
        url = "https://x.test"
        self.assertTrue(rules.can_fetch(f"{url}/urun/casio", UA))
        self.assertFalse(rules.can_fetch(f"{url}/kategori?q=1", UA))
        self.assertFalse(rules.can_fetch(f"{url}/arama", UA))
        self.assertTrue(rules.can_fetch(f"{url}/arama/izinli/x", UA))
        self.assertFalse(rules.can_fetch(f"{url}/katalog.pdf", UA))
        self.assertTrue(rules.can_fetch(f"{url}/katalog.pdf?v=1", UA))
        self.assertTrue(rules.can_fetch(f"{url}/robots.txt", UA))
        self.assertEqual(rules.crawl_delay(UA), 2.0)
        self.assertEqual(rules.sitemaps, ["https://x.test/s.xml"])

    def test_specific_agent_group_wins(self):
        rules = RobotsRules.parse("User-agent: *\nDisallow: /\n\nUser-agent: SaatKarsilastirma\nAllow: /\n")
        self.assertTrue(rules.can_fetch("https://x.test/a", UA))
        self.assertFalse(rules.can_fetch("https://x.test/a", "BaskaBot/1.0"))

    def test_empty_disallow_allows_everything(self):
        self.assertTrue(RobotsRules.parse("User-agent: *\nDisallow:\n").can_fetch("https://x.test/a", UA))


class CacheTest(unittest.TestCase):
    def test_lru_ttl_and_byte_limit(self):
        now = [0.0]
        cache = TTLCache(ttl=10, max_entries=2, max_bytes=100, clock=lambda: now[0])
        cache.put("a", "1" * 10)
        cache.put("b", "2" * 10)
        cache.get("a")
        cache.put("c", "3" * 10)  # En az kullanılan "b" atılır
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.get("a"), "1" * 10)
        cache.put("big", "x" * 200)  # Sınırdan büyük kayıt hiç alınmaz
        self.assertIsNone(cache.get("big"))
        now[0] = 11
        self.assertIsNone(cache.get("a"))
        self.assertEqual(len(cache), 1)
        cache.put("d", "4" * 60)
        cache.put("e", "5" * 60)  # Bayt sınırı
        self.assertLessEqual(cache.bytes, 100)


def run(coro):
    return asyncio.run(coro)


class ClientTest(unittest.TestCase):
    def test_respects_robots_and_stops_when_blocked(self):
        calls = []

        def handler(url):
            calls.append(path_of(url))
            if path_of(url) == "/robots.txt":
                return Response(200, "User-agent: *\nDisallow: /arama\n")
            if path_of(url) == "/engel":
                return Response(403)
            return Response(200, "ok")

        async def scenario():
            scraper = scraper_for(handler)
            self.assertEqual(await scraper.get_text("https://x.test/urun"), "ok")
            with self.assertRaises(RobotsDenied):
                await scraper.get_text("https://x.test/arama?q=1")
            with self.assertRaises(Blocked):
                await scraper.get_text("https://x.test/engel")
            with self.assertRaises(Blocked):
                await scraper.get_text("https://x.test/urun2")

        run(scenario())
        self.assertNotIn("/arama", calls)
        self.assertNotIn("/urun2", calls)
        self.assertEqual(calls.count("/robots.txt"), 1)

    def test_long_crawl_delay_blocks_site_and_robots_is_not_refetched(self):
        calls = []

        def handler(url):
            calls.append(path_of(url))
            return Response(200, "User-agent: *\nCrawl-delay: 30\n")

        async def scenario():
            scraper = scraper_for(handler)
            for _ in range(3):
                with self.assertRaises(Blocked):
                    await scraper.get_text("https://x.test/urun")

        run(scenario())
        self.assertEqual(calls, ["/robots.txt"])  # Eski sürüm her istekte robots.txt'i yeniden indiriyordu.

    def test_robots_server_error_is_treated_as_no(self):
        def handler(url):
            return Response(500) if path_of(url) == "/robots.txt" else Response(200, "ok")

        async def scenario():
            with self.assertRaises(Blocked):
                await scraper_for(handler).get_text("https://x.test/urun")

        run(scenario())

    def test_missing_robots_allows_everything(self):
        def handler(url):
            return Response(404) if path_of(url) == "/robots.txt" else Response(200, "ok")

        self.assertEqual(run(scraper_for(handler).get_text("https://x.test/urun")), "ok")

    def test_503_is_retried_with_backoff_then_succeeds(self):
        attempts = {"n": 0}

        def handler(url):
            if path_of(url) == "/robots.txt":
                return ROBOTS_OK
            attempts["n"] += 1
            return Response(503) if attempts["n"] < 3 else Response(200, "tamam")

        scraper = scraper_for(handler, retries=2)
        self.assertEqual(run(scraper.get_text("https://x.test/u")), "tamam")
        self.assertEqual(scraper.stats.retries, 2)

    def test_retries_are_bounded(self):
        def handler(url):
            return ROBOTS_OK if path_of(url) == "/robots.txt" else Response(503)

        scraper = scraper_for(handler, retries=2)
        with self.assertRaises(FetchError):
            run(scraper.get_text("https://x.test/u"))
        self.assertEqual(scraper.stats.status[503], 3)

    def test_429_short_retry_after_is_honoured_long_one_blocks(self):
        state = {"n": 0}

        def handler(url):
            if path_of(url) == "/robots.txt":
                return ROBOTS_OK
            state["n"] += 1
            if path_of(url) == "/kisa":
                return Response(429, headers={"retry-after": "0.01"}) if state["n"] == 1 else Response(200, "ok")
            return Response(429, headers={"retry-after": "3600"})

        async def scenario():
            scraper = scraper_for(handler)
            self.assertEqual(await scraper.get_text("https://x.test/kisa"), "ok")
            with self.assertRaises(Blocked):
                await scraper.get_text("https://x.test/uzun")
            with self.assertRaises(Blocked):  # Site artık beklemede
                await scraper.get_text("https://x.test/kisa2")

        run(scenario())

    def test_timeout_is_retried_and_reported_as_fetch_error(self):
        async def slow(url, headers):
            if path_of(url) == "/robots.txt":
                return ROBOTS_OK
            await asyncio.sleep(5)

        async def scenario():
            scraper = AsyncScraper(FakeTransport(slow), FAST.with_(request_timeout=0.05, retries=1))
            with self.assertRaises(FetchError):
                await scraper.get_text("https://x.test/u")
            return scraper

        scraper = run(scenario())
        self.assertEqual(scraper.stats.status["TransportError"], 2)

    def test_circuit_opens_after_repeated_failures(self):
        def handler(url):
            return ROBOTS_OK if path_of(url) == "/robots.txt" else Response(502)

        async def scenario():
            scraper = scraper_for(handler, retries=0, circuit_threshold=2, circuit_cooldown=60)
            for i in range(2):
                with self.assertRaises(FetchError):
                    await scraper.get_text(f"https://x.test/{i}")
            before = scraper.stats.requests
            with self.assertRaises(FetchError):
                await scraper.get_text("https://x.test/3")
            self.assertEqual(scraper.stats.requests, before)  # Devre açık: ağa gidilmedi

        run(scenario())

    def test_circuit_stays_closed_while_site_keeps_answering(self):
        """Yavaş yeniden denenen başarısız adresler sona yığılsa da site ayaktaysa devre açılmaz."""
        def handler(url):
            path = path_of(url)
            if path == "/robots.txt":
                return ROBOTS_OK
            return Response(503) if path.startswith("/bad") else Response(200, "ok")

        async def scenario():
            scraper = scraper_for(handler, retries=2, backoff_base=0.03, backoff_max=0.05,
                                  per_host_concurrency=4, circuit_threshold=2, circuit_cooldown=60)
            urls = [f"https://x.test/bad{i}" for i in range(3)] + [f"https://x.test/ok{i}" for i in range(6)]
            results = await asyncio.gather(*(scraper.get_text(u) for u in urls), return_exceptions=True)
            self.assertTrue(all(isinstance(r, FetchError) for r in results[:3]), results[:3])
            self.assertEqual(results[3:], ["ok"] * 6)  # Devre açılsaydı bunlar "yanıt vermiyor" alırdı
            self.assertEqual(await scraper.get_text("https://x.test/ok-later"), "ok")

        run(scenario())

    def test_huge_body_is_rejected_without_retry(self):
        def handler(url):
            return ROBOTS_OK if path_of(url) == "/robots.txt" else Response(200, "x" * 5000)

        scraper = scraper_for(handler, max_body_bytes=1000)
        with self.assertRaises(ResponseTooLarge):
            run(scraper.get_text("https://x.test/u"))
        self.assertEqual(scraper.stats.retries, 0)

    def test_single_flight_and_cache(self):
        calls = []

        async def handler(url, headers):
            calls.append(path_of(url))
            await asyncio.sleep(0.02)
            return ROBOTS_OK if path_of(url) == "/robots.txt" else Response(200, "sayfa")

        async def scenario():
            scraper = AsyncScraper(FakeTransport(handler), FAST)
            texts = await asyncio.gather(*(scraper.get_text("https://x.test/u") for _ in range(50)))
            self.assertEqual(set(texts), {"sayfa"})
            await scraper.get_text("https://x.test/u")  # Önbellekten
            await scraper.get_text("https://x.test/u", use_cache=False)  # Ağdan
            return scraper

        scraper = run(scenario())
        self.assertEqual(calls.count("/u"), 2)
        self.assertEqual(scraper.stats.coalesced, 49)
        self.assertEqual(scraper.stats.cache_hits, 1)

    def test_cancelled_leader_does_not_cancel_followers(self):
        async def handler(url, headers):
            await asyncio.sleep(0.05)
            return ROBOTS_OK if path_of(url) == "/robots.txt" else Response(200, "sayfa")

        async def scenario():
            scraper = AsyncScraper(FakeTransport(handler), FAST)
            leader = asyncio.ensure_future(scraper.get_text("https://x.test/u"))
            await asyncio.sleep(0.01)
            follower = asyncio.ensure_future(scraper.get_text("https://x.test/u"))
            await asyncio.sleep(0.01)
            leader.cancel()
            self.assertEqual(await follower, "sayfa")

        run(scenario())

    def test_concurrency_limits_global_and_per_host(self):
        active = {"global": 0, "peak": 0}
        per_host: dict[str, list[int]] = {}

        async def handler(url, headers):
            host = url.split("/")[2]
            counts = per_host.setdefault(host, [0, 0])
            active["global"] += 1
            counts[0] += 1
            active["peak"] = max(active["peak"], active["global"])
            counts[1] = max(counts[1], counts[0])
            await asyncio.sleep(0.005)
            active["global"] -= 1
            counts[0] -= 1
            return ROBOTS_OK if url.endswith("/robots.txt") else Response(200, url)

        async def scenario():
            scraper = AsyncScraper(FakeTransport(handler), FAST.with_(global_concurrency=6, per_host_concurrency=2))
            urls = [f"https://h{h}.test/p{i}" for h in range(10) for i in range(20)]
            await asyncio.gather(*(scraper.get_text(u) for u in urls))

        run(scenario())
        self.assertLessEqual(active["peak"], 6)
        self.assertTrue(all(peak <= 2 for _, peak in per_host.values()))

    def test_per_host_pacing_spaces_requests(self):
        stamps = []
        loop_time = []

        async def handler(url, headers):
            stamps.append(asyncio.get_running_loop().time())
            return ROBOTS_OK if url.endswith("/robots.txt") else Response(200, "ok")

        async def scenario():
            loop_time.append(asyncio.get_running_loop().time())
            scraper = AsyncScraper(FakeTransport(handler), FAST.with_(min_delay=0.05, per_host_concurrency=4))
            await asyncio.gather(*(scraper.get_text(f"https://x.test/{i}") for i in range(5)))

        run(scenario())
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        self.assertTrue(all(gap >= 0.045 for gap in gaps), gaps)  # robots + 5 sayfa, aralar ≥ min_delay


class MockOnlyGuardTest(unittest.TestCase):
    """MOCK_SCRAPER=true iken gerçek taşıyıcılar yalnız yerel sahte sunuculara bağlanır."""

    def setUp(self):
        import os
        self._old = os.environ.get("MOCK_SCRAPER")
        os.environ["MOCK_SCRAPER"] = "true"

    def tearDown(self):
        import os
        if self._old is None:
            os.environ.pop("MOCK_SCRAPER", None)
        else:
            os.environ["MOCK_SCRAPER"] = self._old

    def test_guard_allows_local_and_rejects_live(self):
        from saat.scraper.errors import LiveNetworkDisabled
        from saat.scraper.transport import guard_live
        for url in ("http://127.0.0.1:8000/x", "http://localhost/", "http://[::1]:9/", "https://x.test/p",
                    "http://shop.localhost/"):
            guard_live(url)
        for url in ("https://www.saat.com.tr/", "https://127.0.0.1.evil.com/", "https://test.com/"):
            with self.assertRaises(LiveNetworkDisabled):
                guard_live(url)

    def test_stdlib_transport_never_connects_to_live_host(self):
        from saat.scraper.errors import LiveNetworkDisabled
        from saat.scraper.transport import StdlibTransport
        with self.assertRaises(LiveNetworkDisabled):
            run(StdlibTransport().get("https://example.com/", {}, 1, 1000, 0))

    def test_httpx_transport_never_connects_to_live_host(self):
        try:
            from saat.scraper.transport import HttpxTransport
            transport = HttpxTransport()
        except ImportError:
            self.skipTest("httpx kurulu değil")
        from saat.scraper.errors import LiveNetworkDisabled

        async def scenario():
            try:
                await transport.get("https://example.com/", {}, 1, 1000, 0)
            finally:
                await transport.aclose()
        with self.assertRaises(LiveNetworkDisabled):
            run(scenario())


if __name__ == "__main__":
    unittest.main()
