"""Sitelere saygılı, eşzamansız ve hataya dayanıklı HTTP istemcisi.

Katmanlar (dıştan içe):
1. Önbellek: aynı adres `cache_ttl` boyunca yeniden indirilmez.
2. Tek uçuş (single-flight): aynı adres için aynı anda gelen istekler tek bir ağ isteğini bekler.
3. Site durumu: engellenen (401/403/429) site `block_cooldown` boyunca hiç istenmez;
   üst üste başarısız olan sitenin devresi `circuit_cooldown` boyunca açılır.
4. robots.txt: site başına bir kez okunur (tek uçuş), her adres denetlenir, Crawl-delay uygulanır.
5. Site başına eşzamanlılık (`per_host_concurrency`, varsayılan 1) ve hız sınırı
   (`min_delay`): istek aralıkları önceden ayrılır, kilit gerektirmez.
6. Genel eşzamanlılık (`global_concurrency`): yalnızca gerçek ağ çağrısı sırasında tutulur;
   bekleyen (hız sınırına takılan) istekler genel kotayı işgal etmez.
7. Yeniden deneme: zaman aşımı, bağlantı hatası ve 5xx için üstel bekleme + rastgelelik
   (jitter). 429'da `Retry-After` makulse beklenir, değilse site bırakılır. Bekleme sitenin
   bir sonraki istek zamanını öteler; aynı siteye giden diğer istekler de yavaşlar.

Engel aşma, proxy, tarayıcı veya TLS taklidi yoktur.
"""
import asyncio
import random
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from .. import config
from .cache import TTLCache
from .errors import Blocked, FetchError, ResponseTooLarge, RobotsDenied, TransportError
from .robots import RobotsRules
from .transport import Response, Transport, default_transport

RETRYABLE_STATUS = {500, 502, 503, 504, 520, 522, 524}
BLOCK_STATUS = {401, 403}


@dataclass
class _Host:
    sem: asyncio.Semaphore
    delay: float
    next_at: float = 0.0
    robots: RobotsRules | None = None
    robots_task: "asyncio.Future | None" = None
    blocked_until: float = 0.0
    block_reason: str = ""
    circuit_until: float = 0.0
    failures: int = 0
    base_delay: float = 0.0  # robots.txt Crawl-delay dahil olağan bekleme
    last_sent: float = float("-inf")  # Siteye son isteğin gerçekten gönderildiği an
    last_ok: float = float("-inf")  # Siteden son başarılı (yeniden denenmeyen) yanıtın geldiği an


@dataclass
class ScraperStats:
    requests: int = 0  # Ağa giden istek (yeniden denemeler dahil)
    retries: int = 0
    cache_hits: int = 0
    coalesced: int = 0  # Tek uçuşla paylaşılan istek
    blocked_hosts: set = field(default_factory=set)
    status: Counter = field(default_factory=Counter)  # HTTP kodu veya hata türü
    latencies: deque = field(default_factory=lambda: deque(maxlen=20000))  # Ağ çağrısı süresi (sn)
    peak_inflight: int = 0
    inflight: int = 0

    def snapshot(self) -> dict:
        lat = sorted(self.latencies)

        def pct(p: float) -> float | None:
            return round(lat[min(len(lat) - 1, int(p * len(lat)))] * 1000, 2) if lat else None

        return {"requests": self.requests, "retries": self.retries, "cache_hits": self.cache_hits,
                "coalesced": self.coalesced, "blocked_hosts": sorted(self.blocked_hosts),
                "status": dict(self.status), "peak_inflight": self.peak_inflight,
                "latency_ms": {"p50": pct(0.50), "p95": pct(0.95), "p99": pct(0.99),
                               "max": round(lat[-1] * 1000, 2) if lat else None}}


def _retry_after(response: Response, now_wall: float) -> float | None:
    value = response.header("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - now_wall)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


class AsyncScraper:
    def __init__(self, transport: Transport | None = None, settings: config.ScraperSettings | None = None,
                 *, clock=time.monotonic, sleep=asyncio.sleep, rng: random.Random | None = None) -> None:
        self.settings = settings or config.SCRAPER
        self._transport = transport or default_transport()
        self._clock, self._sleep = clock, sleep
        self._rng = rng or random.Random()
        self._global = asyncio.Semaphore(self.settings.global_concurrency)
        self._hosts: dict[str, _Host] = {}
        self._inflight: dict[str, asyncio.Future] = {}
        self._named_locks: dict[str, asyncio.Lock] = {}
        self.cache = TTLCache(self.settings.cache_ttl, self.settings.cache_max_entries,
                              self.settings.cache_max_bytes, clock=clock)
        self.stats = ScraperStats()
        self._headers = {"User-Agent": self.settings.user_agent,
                         "Accept-Language": self.settings.accept_language}

    # ---- Genel arayüz -------------------------------------------------------------

    async def get_text(self, url: str, use_cache: bool = True) -> str:
        """Sayfanın metni. `FetchError` (ve alt türleri) dışında istisna fırlatmaz."""
        if use_cache:
            cached = self.cache.get(url)
            if cached is not None:
                self.stats.cache_hits += 1
                return cached
        shared = self._inflight.get(url)
        if shared is not None:
            self.stats.coalesced += 1
            await asyncio.wait({shared})  # Paylaşılan iş iptal edilse de bekleyen iptal olmaz.
            if not shared.cancelled():
                return shared.result()
        future = asyncio.get_running_loop().create_future()
        future.add_done_callback(lambda f: f.cancelled() or f.exception())  # "hiç okunmadı" uyarısı olmasın
        self._inflight[url] = future
        try:
            text = await self._fetch(url)
        except asyncio.CancelledError:
            future.cancel()
            raise
        except FetchError as exc:
            future.set_exception(exc)
            raise
        except Exception as exc:  # Beklenmeyen hata da üst katmana FetchError olarak gider.
            error = FetchError(f"{type(exc).__name__}: {exc}")
            future.set_exception(error)
            raise error from exc
        finally:
            if self._inflight.get(url) is future:
                del self._inflight[url]
        self.cache.put(url, text)
        future.set_result(text)
        return text

    async def warm(self, url: str) -> None:
        """robots.txt önceden okunur; ilk aramanın ilk isteği beklemesin."""
        try:
            await self._robots_for(url)
        except FetchError:
            pass

    def lock_for(self, name: str) -> asyncio.Lock:
        """Aynı işin (ör. bir sitenin kataloğu) aynı anda iki kez yapılmaması için."""
        lock = self._named_locks.get(name)
        if lock is None:
            lock = self._named_locks[name] = asyncio.Lock()
        return lock

    def is_blocked(self, url: str) -> bool:
        host = self._hosts.get(self._origin(url))
        return bool(host and self._clock() < host.blocked_until)

    async def aclose(self) -> None:
        await self._transport.aclose()

    # ---- İç işler ------------------------------------------------------------------

    @staticmethod
    def _origin(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _host(self, origin: str) -> _Host:
        host = self._hosts.get(origin)
        if host is None:
            host = self._hosts[origin] = _Host(asyncio.Semaphore(self.settings.per_host_concurrency),
                                               self.settings.min_delay, base_delay=self.settings.min_delay)
        return host

    def _block(self, origin: str, host: _Host, reason: str) -> Blocked:
        host.blocked_until = self._clock() + self.settings.block_cooldown
        host.block_reason = reason
        self.stats.blocked_hosts.add(origin)
        return Blocked(f"{reason}: {origin}")

    def _check_host(self, origin: str, host: _Host) -> None:
        now = self._clock()
        if now < host.blocked_until:
            raise Blocked(f"Site bir süre önce erişimi reddetti ({host.block_reason}): {origin}")
        if now < host.circuit_until:
            raise FetchError(f"Site yanıt vermiyor, kısa süre beklenecek: {origin}")

    def _backoff(self, attempt: int) -> float:
        base = min(self.settings.backoff_max, self.settings.backoff_base * (2 ** attempt))
        return base * (0.5 + self._rng.random())  # ±%50 jitter: aynı anda düşen istekler yığılmasın

    async def _robots_for(self, url: str) -> RobotsRules:
        origin = self._origin(url)
        host = self._host(origin)
        self._check_host(origin, host)
        if host.robots is not None:
            return host.robots
        if host.robots_task is None or (host.robots_task.done() and host.robots_task.exception()):
            host.robots_task = asyncio.ensure_future(self._load_robots(origin, host))
            host.robots_task.add_done_callback(lambda f: f.cancelled() or f.exception())
        await asyncio.wait({host.robots_task})
        if host.robots_task.cancelled():
            host.robots_task = None
            raise FetchError(f"robots.txt okuması iptal edildi: {origin}")
        return host.robots_task.result()

    async def _load_robots(self, origin: str, host: _Host) -> RobotsRules:
        try:
            response = await self._request(origin + "/robots.txt", origin, host)
        except Blocked:
            raise
        except FetchError as exc:
            raise self._block(origin, host, f"robots.txt okunamadı ({exc})") from exc
        if response.status == 200:
            rules = RobotsRules.parse(response.text)
        elif 400 <= response.status < 500:
            rules = RobotsRules.allow_all()  # robots.txt yok: kısıt da yok
        else:
            raise self._block(origin, host, f"robots.txt HTTP {response.status}")
        delay = rules.crawl_delay(self.settings.user_agent)
        if delay:
            if delay > self.settings.max_crawl_delay:
                raise self._block(origin, host, f"robots.txt {delay:.0f} sn bekleme istiyor")
            host.delay = max(host.delay, delay)
            host.base_delay = max(host.base_delay, delay)
        host.robots = rules
        return rules

    async def _fetch(self, url: str) -> str:
        origin = self._origin(url)
        robots = await self._robots_for(url)
        if not robots.can_fetch(url, self.settings.user_agent):
            raise RobotsDenied(url)
        host = self._host(origin)
        response = await self._request(url, origin, host)
        if response.status != 200:
            raise FetchError(f"HTTP {response.status}: {url}")
        return response.text

    async def _request(self, url: str, origin: str, host: _Host) -> Response:
        """Yeniden denemeli tek istek. 2xx-4xx yanıtı döndürür; 401/403/429'da `Blocked` fırlatır."""
        settings = self.settings
        last_error = ""
        started = self._clock()
        for attempt in range(settings.retries + 1):
            self._check_host(origin, host)
            response, error = await self._send(url, host)
            if response is not None:
                self.stats.status[response.status] += 1
                if response.status in BLOCK_STATUS:
                    raise self._block(origin, host, f"HTTP {response.status}")
                if response.status == 429:
                    # Çarpımsal yavaşlama: site "yavaş" dedi, bu sitedeki tüm istekler seyrekleşir.
                    host.delay = min(max(host.delay * 2, host.base_delay * 2, 0.05),
                                     max(host.base_delay * 8, 2.0), settings.max_crawl_delay)
                    wait = _retry_after(response, time.time())
                    if attempt < settings.retries and (wait is None or wait <= settings.retry_after_cap):
                        self._defer(host, wait if wait is not None else self._backoff(attempt))
                        self.stats.retries += 1
                        continue
                    raise self._block(origin, host, "HTTP 429")
                if response.status in RETRYABLE_STATUS:
                    last_error = f"HTTP {response.status}"
                    if attempt < settings.retries:
                        wait = _retry_after(response, time.time())
                        self._defer(host, min(wait, settings.retry_after_cap) if wait is not None
                                    else self._backoff(attempt))
                        self.stats.retries += 1
                        continue
                    break
                host.failures = 0
                host.last_ok = self._clock()
                if host.delay > host.base_delay:  # Başarılı yanıtla hız yavaşça eski haline döner
                    host.delay = max(host.base_delay, host.delay * 0.5)
                return response
            if isinstance(error, Blocked):
                raise error
            self.stats.status[type(error).__name__] += 1
            if isinstance(error, ResponseTooLarge):
                raise error
            last_error = str(error)
            if attempt < settings.retries:
                self._defer(host, self._backoff(attempt))
                self.stats.retries += 1
        # Devre "site çöktü" içindir. Bu adres denenirken site başka bir isteğe başarıyla yanıt verdiyse
        # site ayakta, yalnız bu adres şanssız: üst üste hata sayılmaz. Aksi halde yeniden denemeleri
        # uzun süren başarısız adresler sona yığılıp ayakta olan siteye devre açtırıyordu.
        if host.last_ok > started:
            raise FetchError(f"{last_error} ({settings.retries + 1} deneme): {url}")
        host.failures += 1
        if host.failures >= settings.circuit_threshold:
            host.circuit_until = self._clock() + settings.circuit_cooldown
            host.failures = 0
        raise FetchError(f"{last_error} ({settings.retries + 1} deneme): {url}")

    def _defer(self, host: _Host, seconds: float) -> None:
        host.next_at = max(host.next_at, self._clock() + seconds)

    async def _send(self, url: str, host: _Host) -> tuple[Response | None, Exception | None]:
        settings = self.settings
        async with host.sem:
            # Hız sınırı: sıradaki zaman dilimi ayrılır, sonra beklenir. Bekleme genel kotayı tutmaz.
            now = self._clock()
            wait = host.next_at - now
            host.next_at = max(now, host.next_at) + host.delay
            if wait > 0:
                await self._sleep(wait)
            # Ayrılan dilim yalnızca bir alt sınırdır: önceki istek geç uyandıysa (Windows zamanlayıcı
            # sapması ~15 ms) gerçek gönderimler arası boşluk min_delay'in altına düşebilir. Son gerçek
            # gönderimden bu yana geçen süre de denetlenir. Denetim ile atama arasında await yoktur.
            for _ in range(3):
                gap = host.last_sent + host.delay - self._clock()
                if gap <= 0:
                    break
                await self._sleep(gap)
            host.last_sent = self._clock()
            # Beklerken site engellendiyse (başka bir istek 403/429 aldıysa) bu istek hiç gönderilmez.
            if self._clock() < host.blocked_until:
                return None, Blocked(f"Site beklerken erişimi reddetti ({host.block_reason})")
            async with self._global:
                self.stats.requests += 1
                self.stats.inflight += 1
                self.stats.peak_inflight = max(self.stats.peak_inflight, self.stats.inflight)
                started = time.perf_counter()
                try:
                    response = await asyncio.wait_for(
                        self._transport.get(url, self._headers, settings.request_timeout,
                                            settings.max_body_bytes, settings.max_redirects),
                        settings.request_timeout)
                    return response, None
                except asyncio.TimeoutError:
                    return None, TransportError(f"Zaman aşımı: {url}")
                except FetchError as exc:
                    return None, exc
                finally:
                    self.stats.inflight -= 1
                    self.stats.latencies.append(time.perf_counter() - started)
