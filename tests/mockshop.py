"""Sahte saat perakendecileri: gerçek sitelere istek atmadan yük ve kaos testi.

Her perakendeci ayrı bir portta dinleyen gerçek bir HTTP sunucusudur; istemci açısından
ayrı bir sitedir (site başına hız sınırı ve eşzamanlılık böylece gerçekten sınanır).

Dünya (`World`) bir tohumdan (seed) deterministik üretilir. Aynı tohumla ana süreç ve
sunucu alt süreci aynı saatleri, fiyatları ve "doğru cevabı" (ground truth) bilir.

Kaos profili perakendeci başına ayarlanır: eksik fiyat, değişen şablon (JSON-LD yerine
microdata/OpenGraph ya da hiç yapısal veri yok), bozuk JSON, 429 + Retry-After, 503,
zaman aşımı, bağlantı kopması, yanlış para birimi, negatif fiyat, aşırı büyük gövde,
robots.txt hatası/yasak ve belirli sayıda istekten sonra kalıcı 403.
"""
import asyncio
import hashlib
import json
import multiprocessing
import random
import threading
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

from saat.core.sites import BRAND_LISTED, SELF_DECLARED, Site

BRANDS = ("longines", "tissot", "casio", "seiko")


@dataclass(frozen=True)
class Watch:
    brand: str
    reference: str  # Ekranda yazıldığı gibi: `L3.781.4.76.9`, `GA-2100-1ADR`
    ref_key: str  # Ayraçsız büyük harf: eşleştirmenin anahtarı
    slug: str
    title: str
    base_kurus: int


@dataclass
class Chaos:
    template: str = "jsonld"  # jsonld | graph | ersa | microdata | og | none
    missing_price: float = 0.0
    broken_json: float = 0.0  # Ersa tarzı: geçersiz JSON ama alanlar okunabilir
    garbage_json: float = 0.0  # Tamamen bozuk, kurtarılamaz
    wrong_currency: float = 0.0
    negative_price: float = 0.0
    rate_429: float = 0.0
    retry_after: str = "0.05"
    rate_503: float = 0.0
    timeout: float = 0.0  # Bu olasılıkla yanıt `hang_seconds` boyunca gelmez
    hang_seconds: float = 3.0
    reset: float = 0.0  # Gövde yarıda kesilir
    huge_body: float = 0.0
    block_after: int = 0  # >0 ise bu kadar ürün isteğinden sonra kalıcı 403
    robots_status: int = 200
    robots_disallow_products: bool = False
    sitemap_status: int = 200
    latency_ms: float = 2.0
    jitter_ms: float = 3.0


@dataclass
class RetailerSpec:
    key: str
    name: str
    official: bool
    chaos: Chaos = field(default_factory=Chaos)


@dataclass
class WorldSpec:
    seed: int = 7
    n_refs: int = 240
    retailers: list[RetailerSpec] = field(default_factory=list)
    carry_ratio: float = 0.6


def _h(*parts) -> int:
    return int(hashlib.blake2b("|".join(map(str, parts)).encode(), digest_size=8).hexdigest(), 16)


def make_watches(seed: int, n: int) -> list[Watch]:
    rng = random.Random(seed)
    watches, seen = [], set()
    while len(watches) < n:
        brand = BRANDS[len(watches) % len(BRANDS)]
        if brand == "longines":
            digits = "".join(rng.choice("0123456789") for _ in range(8))
            ref = f"L{digits[0]}.{digits[1:4]}.{digits[4]}.{digits[5:7]}.{digits[7]}"
            key = "L" + digits
            slug = f"longines-{key.lower()}-kol-saati"
            title, base = f"Longines HydroConquest {ref} Erkek Kol Saati", rng.randint(40_000, 260_000)
        elif brand == "tissot":
            digits = "".join(rng.choice("0123456789") for _ in range(13))
            ref = f"T{digits[:3]}.{digits[3:6]}.{digits[6:8]}.{digits[8:11]}.{digits[11:]}"
            key = "T" + digits
            slug = f"tissot-prx-{key.lower()}"
            title, base = f"Tissot PRX {ref}", rng.randint(15_000, 90_000)
        elif brand == "casio":
            ref = f"{rng.choice(['GA', 'GBD', 'MTP', 'ECB', 'AE'])}-{rng.randint(100, 9999)}" \
                  f"{rng.choice(['', 'D', 'RC'])}-{rng.randint(1, 9)}{rng.choice(['ADR', 'AVDF', 'DR'])}"
            key = ref.replace("-", "")
            slug = f"casio-{ref.lower()}-kol-saati-{rng.randint(10000, 99999)}"
            title, base = f"Casio G-Shock {ref} Kol Saati", rng.randint(1_500, 25_000)
        else:
            ref = f"{rng.choice(['SRPD', 'SSB', 'SUR', 'SWR'])}{rng.randint(10, 99)}" \
                  f"{rng.choice(['K1', 'P1', 'J1'])}"
            key = ref
            slug = f"seiko-5-sports-{ref.lower()}-erkek-kol-saati"
            title, base = f"Seiko 5 Sports {ref} Erkek", rng.randint(5_000, 60_000)
        if key in seen:
            continue
        seen.add(key)
        watches.append(Watch(brand, ref, key, slug, title, base * 100 + rng.choice([0, 0, 0, 50, 99])))
    return watches


class World:
    def __init__(self, spec: WorldSpec) -> None:
        self.spec = spec
        self.watches = make_watches(spec.seed, spec.n_refs)
        self.by_slug = {w.slug: w for w in self.watches}
        self.retailers = {r.key: r for r in spec.retailers}
        # (perakendeci, ref_key) -> (fiyat kuruş, stok)
        self.stock: dict[tuple[str, str], tuple[int, str]] = {}
        for retailer in spec.retailers:
            for watch in self.watches:
                if _h(spec.seed, retailer.key, watch.ref_key) % 1000 >= spec.carry_ratio * 1000:
                    continue
                if watch.brand in ("longines", "tissot"):
                    price = watch.base_kurus  # Distribütör fiyatı: her yerde aynı
                else:
                    step = (_h("p", retailer.key, watch.ref_key) % 21) - 10  # -%10..+%10
                    price = max(100, watch.base_kurus * (100 + step) // 100)
                availability = "OutOfStock" if _h("s", retailer.key, watch.ref_key) % 10 == 0 else "InStock"
                self.stock[(retailer.key, watch.ref_key)] = (price, availability)

    def carried(self, retailer: str) -> list[Watch]:
        return [w for w in self.watches if (retailer, w.ref_key) in self.stock]


def default_retailers(n: int, chaos: dict[str, Chaos] | None = None) -> list[RetailerSpec]:
    chaos = chaos or {}
    templates = ["jsonld", "graph", "ersa", "jsonld"]
    retailers = []
    for i in range(n):
        key = f"r{i:02d}"
        retailers.append(RetailerSpec(key, f"Perakendeci {i:02d}", official=i % 3 == 0,
                                      chaos=chaos.get(key, Chaos(template=templates[i % len(templates)]))))
    return retailers


def sites_for(world: World, ports: dict[str, int]) -> tuple[Site, ...]:
    return tuple(
        Site(key=r.key, name=r.name, home=f"http://127.0.0.1:{ports[r.key]}",
             product_sitemaps=(f"http://127.0.0.1:{ports[r.key]}/sitemap.xml",),
             default_tier=BRAND_LISTED if r.official else SELF_DECLARED, default_note="Sahte perakendeci")
        for r in world.spec.retailers)


# ---- Sayfa üretimi ----------------------------------------------------------------------

def product_html(watch: Watch, price_kurus: int, availability: str, chaos: Chaos, rng: random.Random) -> str:
    price = f"{price_kurus // 100}.{price_kurus % 100:02d}"
    currency = "TRY"
    if rng.random() < chaos.wrong_currency:
        currency = "USD"
    if rng.random() < chaos.negative_price:
        price = "-" + price
    offers = {"@type": "Offer", "price": price, "priceCurrency": currency,
              "availability": f"https://schema.org/{availability}"}
    if rng.random() < chaos.missing_price:
        offers.pop("price")
    product = {"@context": "https://schema.org", "@type": "Product", "name": watch.title,
               "sku": watch.reference, "brand": {"@type": "Brand", "name": watch.brand.upper()},
               "offers": offers}
    head = f"<html><head><title>{watch.title} | Saat</title>"
    nav = "<nav>" + "".join(f'<a href="/kategori/{i}">Kategori {i}</a>' for i in range(30)) + "</nav>"
    if rng.random() < chaos.garbage_json:
        return head + '<script type="application/ld+json">{"@type": "Pro</script></head><body>' + nav + "</body></html>"
    template = chaos.template
    if template == "none":
        return head + f'</head><body>{nav}<div class="yeni-fiyat-alani">{price} TL</div></body></html>'
    if template == "microdata":
        price_tag = f'<meta itemprop="price" content="{price}">' if "price" in offers else ""
        return (head + f'</head><body>{nav}<div itemscope itemtype="https://schema.org/Product">'
                f'<h1 itemprop="name">{watch.title}</h1><span itemprop="sku">{watch.reference}</span>'
                f'{price_tag}<meta itemprop="priceCurrency" content="{currency}">'
                f'<link itemprop="availability" href="https://schema.org/{availability}"></div></body></html>')
    if template == "og":
        price_tag = f'<meta property="product:price:amount" content="{price}">' if "price" in offers else ""
        return (head + f'<meta property="og:title" content="{watch.title}">{price_tag}'
                       f'<meta property="product:price:currency" content="{currency}">'
                       f'<meta property="product:availability" content="{availability.lower()}">'
                       f"</head><body>{nav}</body></html>")
    if template == "graph":
        body = json.dumps({"@context": "https://schema.org", "@graph": [{"@type": "BreadcrumbList"}, product]})
    elif template == "ersa" or rng.random() < chaos.broken_json:
        body = json.dumps(product).replace('"name": "%s"' % watch.title,
                                           '"name": "%s", "image": "x.jpg","S").Replace(" ", "").jpg"' % watch.title)
    else:
        body = json.dumps(product)
    return head + f'<script type="application/ld+json">{body}</script></head><body>{nav}</body></html>'


def sitemap_xml(base: str, watches: list[Watch]) -> str:
    urls = [f"{base}/p/{w.slug}" for w in watches] + [f"{base}/kategori/{i}" for i in range(5)]
    return "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


# ---- Sunucu --------------------------------------------------------------------------------

class MockShopServer:
    def __init__(self, world: World) -> None:
        self.world = world
        self.ports: dict[str, int] = {}
        self._servers: list[asyncio.base_events.Server] = []
        self.requests: dict[str, int] = {}
        self.product_requests: dict[str, int] = {}
        self.attempts: dict[str, int] = {}
        self.active: dict[str, int] = {}
        self.peak_active: dict[str, int] = {}
        self.injected: dict[str, int] = {}
        # Engel (403 ya da uzun Retry-After'lı 429) verildikten SONRA gelen ürün istekleri: nezaket ölçüsü
        self.blocked: dict[str, bool] = {}
        self.after_block: dict[str, int] = {}

    async def start(self) -> dict[str, int]:
        for key in self.world.retailers:
            server = await asyncio.start_server(
                lambda r, w, key=key: self._handle(key, r, w), "127.0.0.1", 0, backlog=1024)
            self._servers.append(server)
            self.ports[key] = server.sockets[0].getsockname()[1]
            for name in (self.requests, self.product_requests, self.active, self.peak_active):
                name[key] = 0
        return self.ports

    async def stop(self) -> None:
        for server in self._servers:
            server.close()
        for server in self._servers:
            await server.wait_closed()

    def stats(self) -> dict:
        return {"requests": self.requests, "product_requests": self.product_requests,
                "peak_active": self.peak_active, "injected": self.injected, "after_block": self.after_block}

    def _inject(self, kind: str) -> None:
        self.injected[kind] = self.injected.get(kind, 0) + 1

    async def _handle(self, key: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.active[key] += 1
        self.peak_active[key] = max(self.peak_active[key], self.active[key])
        try:
            line = await reader.readline()
            while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                pass
            parts = line.decode("latin-1").split(" ")
            path = urlsplit(parts[1]).path if len(parts) > 1 else "/"
            if path != "/__stats":
                self.requests[key] += 1
            await self._respond(key, path, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.active[key] -= 1
            try:
                writer.close()
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def _write(self, writer, status: int, body: str, headers: dict | None = None,
                     content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        head = [f"HTTP/1.1 {status} X", f"Content-Type: {content_type}", f"Content-Length: {len(data)}",
                "Connection: close"] + [f"{k}: {v}" for k, v in (headers or {}).items()]
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + data)
        await writer.drain()

    async def _respond(self, key: str, path: str, writer) -> None:
        retailer = self.world.retailers[key]
        chaos = retailer.chaos
        base = f"http://127.0.0.1:{self.ports[key]}"
        if path == "/__stats":
            return await self._write(writer, 200, json.dumps(self.stats()), content_type="application/json")
        attempt = self.attempts[path + key] = self.attempts.get(path + key, 0) + 1
        rng = random.Random(_h(self.world.spec.seed, key, path, attempt))
        await asyncio.sleep((chaos.latency_ms + rng.random() * chaos.jitter_ms) / 1000)
        if path == "/robots.txt":
            if chaos.robots_status != 200:
                self._inject(f"robots_{chaos.robots_status}")
                return await self._write(writer, chaos.robots_status, "hata")
            rules = "User-agent: *\nDisallow: /arama\n" + ("Disallow: /p/\n" if chaos.robots_disallow_products else "")
            return await self._write(writer, 200, rules + f"Sitemap: {base}/sitemap.xml\n", content_type="text/plain")
        if path == "/sitemap.xml":
            if chaos.sitemap_status != 200:
                self._inject(f"sitemap_{chaos.sitemap_status}")
                return await self._write(writer, chaos.sitemap_status, "hata")
            return await self._write(writer, 200, sitemap_xml(base, self.world.carried(key)),
                                     content_type="application/xml")
        if not path.startswith("/p/"):
            return await self._write(writer, 404, "yok")
        self.product_requests[key] += 1
        if self.blocked.get(key):
            self.after_block[key] = self.after_block.get(key, 0) + 1
        if chaos.block_after and self.product_requests[key] > chaos.block_after:
            self._inject("403")
            self.blocked[key] = True
            return await self._write(writer, 403, "Erişim reddedildi")
        roll = rng.random()
        if roll < chaos.rate_429:
            self._inject("429")
            if float(chaos.retry_after) >= 60:
                self.blocked[key] = True
            return await self._write(writer, 429, "Çok fazla istek", {"Retry-After": chaos.retry_after})
        roll -= chaos.rate_429
        if roll < chaos.rate_503:
            self._inject("503")
            return await self._write(writer, 503, "Bakımda")
        roll -= chaos.rate_503
        if roll < chaos.timeout:
            self._inject("timeout")
            await asyncio.sleep(chaos.hang_seconds)
            return
        roll -= chaos.timeout
        if roll < chaos.reset:
            self._inject("reset")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 50000\r\nConnection: close\r\n\r\n<html><scr")
            await writer.drain()
            return
        roll -= chaos.reset
        if roll < chaos.huge_body:
            self._inject("huge")
            return await self._write(writer, 200, "<html>" + "x" * (9 * 1024 * 1024) + "</html>")
        watch = self.world.by_slug.get(path[3:])
        stock = watch and self.world.stock.get((key, watch.ref_key))
        if not stock:
            return await self._write(writer, 404, "Ürün yok")
        price, availability = stock
        return await self._write(writer, 200, product_html(watch, price, availability, chaos, rng))


# ---- Ayrı süreçte çalıştırma (profil ölçümüne sunucu yükü karışmasın) -----------------------

def _serve_process(spec_json: str, conn) -> None:
    spec = spec_from_json(spec_json)

    async def main():
        server = MockShopServer(World(spec))
        conn.send(await server.start())
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()

        def wait_for_parent():  # Windows'ta add_reader yok; ayrı iş parçacığı bekler.
            try:
                conn.recv()
            except (EOFError, OSError):
                pass
            loop.call_soon_threadsafe(stop.set)

        threading.Thread(target=wait_for_parent, daemon=True).start()
        await stop.wait()
        await server.stop()

    asyncio.run(main())


def spec_to_json(spec: WorldSpec) -> str:
    return json.dumps(asdict(spec))


def spec_from_json(text: str) -> WorldSpec:
    data = json.loads(text)
    retailers = [RetailerSpec(r["key"], r["name"], r["official"], Chaos(**r["chaos"])) for r in data.pop("retailers")]
    return WorldSpec(retailers=retailers, **data)


class ServerProcess:
    """`with ServerProcess(spec) as ports:` sunucuları ayrı bir süreçte açar."""

    def __init__(self, spec: WorldSpec) -> None:
        self.spec = spec
        ctx = multiprocessing.get_context("spawn")
        self._parent, child = ctx.Pipe()
        self._process = ctx.Process(target=_serve_process, args=(spec_to_json(spec), child), daemon=True)

    def __enter__(self) -> dict[str, int]:
        self._process.start()
        if not self._parent.poll(30):
            raise RuntimeError("Sahte sunucu başlamadı")
        return self._parent.recv()

    def __exit__(self, *exc) -> None:
        try:
            self._parent.send("stop")
        except (BrokenPipeError, OSError):
            pass
        self._process.join(10)
        if self._process.is_alive():
            self._process.terminate()


def fetch_stats(port: int) -> dict:
    import urllib.request
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/__stats", timeout=10) as response:
        return json.loads(response.read())
