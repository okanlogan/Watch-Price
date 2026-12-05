"""Uygulamayla dağıtılan satıcı kataloğunu üretir: saat/data/katalog.json.gz

Kullanım: python packaging/katalog_paketle.py [--dosya konyali=sitemap.xml]

`--dosya` otomatik okunamayan bir sitenin daha önce kaydedilmiş veya tarayıcıdan elle
indirilmiş sitemap dosyasını kullanır. Site listesi bu sayede fiyatsız da olsa aranabilir.
"""
import argparse
import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["SAAT_DATA_DIR"] = tempfile.mkdtemp(prefix="saat-katalog-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saat.core.sites import SITES, SITES_BY_KEY, keep_url  # noqa: E402
from saat.scraper.client import AsyncScraper  # noqa: E402
from saat.service import catalog_sync  # noqa: E402
from saat.storage import catalog_repo, db  # noqa: E402


def _urls_from_file(site_key: str, path: str) -> list[str]:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    site = SITES_BY_KEY[site_key]
    return [url for url in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text) if keep_url(site, url)]


async def main(files: dict[str, str]) -> None:
    db.init()
    conn = db.connect()
    client = AsyncScraper()
    extra = {key: _urls_from_file(key, path) for key, path in files.items()}
    await asyncio.gather(*(catalog_sync.refresh_site(conn, client, site) for site in SITES if site.key not in extra))
    await client.aclose()
    for row in conn.execute("SELECT site, error FROM catalog_state WHERE error IS NOT NULL"):
        print(f"HATA {row['site']}: {row['error']}")
    counts = catalog_repo.write_bundle(conn, extra=extra)
    for key, count in sorted(counts.items()):
        print(f"{key}: {count}")
    missing = [site.key for site in SITES if site.key not in counts]
    print("eksik:", missing or "yok")
    print(f"dosya: {catalog_repo.BUNDLE_PATH} ({catalog_repo.BUNDLE_PATH.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dosya", action="append", default=[], help="site=sitemap.xml")
    args = parser.parse_args()
    asyncio.run(main(dict(item.split("=", 1) for item in args.dosya)))
