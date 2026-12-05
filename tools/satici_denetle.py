"""Aday satıcının uygulamaya eklenip eklenemeyeceğini uygulamanın kendi istemcisiyle sınar.

Kullanım: python tools/satici_denetle.py www.ornek.com ornek2.com.tr
Çıktı satır başına bir JSON'dur. `verdict` alanı "uygun" ise site `saat/core/sites.py` içine eklenebilir.
"""
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saat.core.productpage import parse_product  # noqa: E402
from saat.scraper.client import AsyncScraper  # noqa: E402
from saat.scraper.errors import Blocked, FetchError, RobotsDenied  # noqa: E402

BRANDS = ("casio", "tissot", "longines", "seiko", "citizen", "guess", "fossil", "orient")
SITEMAP_RE = re.compile(r"(?im)^\s*sitemap:\s*(\S+)")
LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")
MAX_SITEMAP_FILES = 12
MAX_SAMPLE_PAGES = 4


async def _read_sitemaps(client: AsyncScraper, base: str, robots: str) -> tuple[dict[str, int], list[str]]:
    queue = [s if s.startswith("http") else f"{base}/{s.lstrip('/')}" for s in SITEMAP_RE.findall(robots)]
    queue = queue or [f"{base}/sitemap.xml"]
    seen, per_file, urls = set(), {}, []
    while queue and len(seen) < MAX_SITEMAP_FILES:
        sitemap = queue.pop(0)
        if sitemap in seen:
            continue
        seen.add(sitemap)
        try:
            xml = await client.get_text(sitemap)
        except Blocked:
            raise
        except FetchError:
            continue
        locations = LOC_RE.findall(xml)
        if "<sitemapindex" in xml:
            products = [loc for loc in locations if re.search(r"prod|urun|item", loc, re.I)]
            queue = (products or locations) + queue
        else:
            per_file[sitemap] = len(locations)
            urls.extend(locations)
    return per_file, urls


def _samples(urls: list[str]) -> list[str]:
    watch_pages = [u for u in urls if any(b in u.lower() for b in BRANDS)]
    # Kategori adresleri kısa olur; ürün adresi büyük olasılıkla daha uzundur.
    return sorted(watch_pages, key=len, reverse=True)[:40:10][:MAX_SAMPLE_PAGES] or urls[-MAX_SAMPLE_PAGES:]


async def check(client: AsyncScraper, host: str) -> dict:
    base = f"https://{host}"
    result = {"host": host, "verdict": "uygun değil"}
    try:
        robots = await client.get_text(f"{base}/robots.txt")
        per_file, urls = await _read_sitemaps(client, base, robots)
    except FetchError as exc:
        result["reason"] = f"{type(exc).__name__}: {exc}"
        return result
    result["sitemaps"] = per_file
    result["url_count"] = len(set(urls))
    result["brands"] = {b: sum(b in u.lower() for u in urls) for b in BRANDS}
    if not urls:
        result["reason"] = "Ürün sitemap'i yok"
        return result
    for url in _samples(urls):
        try:
            page = parse_product(await client.get_text(url), url)
        except RobotsDenied:
            result["reason"] = "robots.txt ürün sayfasını yasaklıyor"
            return result
        except Blocked as exc:
            result["reason"] = f"Engellendi: {exc}"
            return result
        except FetchError:
            continue
        if page:
            result["verdict"] = "uygun"
            result["sample"] = {"url": url, "title": page.title, "brand": page.brand,
                                "reference": page.reference, "price_kurus": page.price_kurus,
                                "availability": page.availability}
            result.pop("reason", None)
            return result
        result["reason"] = "Örnek sayfada TL fiyatlı ürün verisi yok"
    return result


async def main(hosts: list[str]) -> None:
    client = AsyncScraper()
    for task in asyncio.as_completed([check(client, host) for host in hosts]):
        print(json.dumps(await task, ensure_ascii=False), flush=True)
    await client.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
