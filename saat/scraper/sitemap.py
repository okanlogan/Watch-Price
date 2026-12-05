"""Bir sitenin ürün adreslerini sitemap'lerinden toplar. Yalnızca ağ; veritabanı yok."""
import html
import re

from .. import config
from ..core.sites import Site, keep_url  # noqa: F401 - keep_url geriye dönük ad
from .client import AsyncScraper
from .errors import Blocked, FetchError

_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")
_ROBOTS_SITEMAP = re.compile(r"(?im)^\s*sitemap:\s*(\S+)")
_PRODUCT_HINT = re.compile(r"prod|urun|item", re.I)


async def site_sitemaps(scraper: AsyncScraper, site: Site) -> list[str]:
    """Sitemap dosyalarının adı değişen sitelerde adresler robots.txt'ten okunur."""
    if site.product_sitemaps:
        return list(site.product_sitemaps)
    robots = await scraper.get_text(f"{site.home}/robots.txt")
    return [url if url.startswith("http") else f"{site.home}/{url.lstrip('/')}"
            for url in _ROBOTS_SITEMAP.findall(robots)] or [f"{site.home}/sitemap.xml"]


def parse_sitemap(xml: str) -> tuple[bool, list[str]]:
    """(dizin mi, adresler)"""
    return "<sitemapindex" in xml, [html.unescape(loc) for loc in _LOC.findall(xml)]


async def collect_urls(scraper: AsyncScraper, sitemaps: list[str],
                       limit: int = config.SITEMAP_CHILD_LIMIT) -> set[str]:
    """Sitemap dizinlerini izleyerek ürün adreslerini toplar. Hiçbiri okunamazsa `FetchError`."""
    urls: set[str] = set()
    queue, seen, position = list(sitemaps), set(), 0
    fetched_any = False
    while position < len(queue) and len(seen) < limit:
        sitemap = queue[position]
        position += 1
        if sitemap in seen:
            continue
        seen.add(sitemap)
        try:
            xml = await scraper.get_text(sitemap, use_cache=False)
        except Blocked:
            raise
        except FetchError:
            continue
        fetched_any = True
        is_index, locations = parse_sitemap(xml)
        if is_index:
            products = [loc for loc in locations if _PRODUCT_HINT.search(loc)]
            queue.extend(products or locations)
        else:
            urls.update(locations)
    if not fetched_any:
        raise FetchError("Sitemap okunamadı")
    return urls
