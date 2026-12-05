"""Sitemap kataloğunun veritabanı tarafı: yazma, yerel arama, öneriler. Ağ yok.

Sitelerin kendi arama sayfaları robots.txt ile yasak olduğundan, kullanıcının yazdığı
saat sitemap'lerden kurulan bu yerel katalogda aranır.
"""
import gzip
import json
import sqlite3
import time
from pathlib import Path

from .. import config
from ..core.query import ParsedQuery, brand_compatible, code_closeness, parse_query, slug_label
from ..core.sites import SITES_BY_KEY, Site, keep_url
from ..core.textnorm import compact, slug_of
from . import db

CATALOG_BLOCKED = "blocked"  # catalog_state.error: site otomatik erişimi reddetti
BUNDLE_PATH = Path(__file__).resolve().parent.parent / "data" / "katalog.json.gz"


def is_fresh(conn: sqlite3.Connection, site_key: str) -> bool:
    row = conn.execute("SELECT refreshed_at FROM catalog_state WHERE site=?", (site_key,)).fetchone()
    return bool(row and row["refreshed_at"] and time.time() - row["refreshed_at"] < config.CATALOG_TTL_SECONDS)


def has_urls(conn: sqlite3.Connection, site_key: str) -> bool:
    return conn.execute("SELECT 1 FROM catalog_url WHERE site=? LIMIT 1", (site_key,)).fetchone() is not None


def url_count(conn: sqlite3.Connection, site_key: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM catalog_url WHERE site=?", (site_key,)).fetchone()[0]


def catalog_error(conn: sqlite3.Connection, site_key: str) -> str | None:
    row = conn.execute("SELECT error FROM catalog_state WHERE site=?", (site_key,)).fetchone()
    return row["error"] if row else None


def replace_urls(conn: sqlite3.Connection, site: Site, urls: set[str], refreshed_at: float) -> None:
    """Tek işlemde: yarıda kalırsa eski katalog (ve dizini) olduğu gibi kalır."""
    rows = [(site.key, url, compact(slug_of(url))) for url in sorted(urls)]
    fts = db.has_fts(conn)
    with conn:
        conn.execute("DELETE FROM catalog_url WHERE site=?", (site.key,))
        conn.executemany("INSERT OR IGNORE INTO catalog_url (site, url, compact) VALUES (?,?,?)", rows)
        if fts:
            conn.execute("DELETE FROM catalog_fts WHERE site=?", (site.key,))
            conn.execute("INSERT INTO catalog_fts (compact, site, url) "
                         "SELECT compact, site, url FROM catalog_url WHERE site=?", (site.key,))
        conn.execute(
            "INSERT INTO catalog_state (site, refreshed_at, url_count, error) VALUES (?,?,?,NULL) "
            "ON CONFLICT(site) DO UPDATE SET refreshed_at=excluded.refreshed_at, "
            "url_count=excluded.url_count, error=NULL", (site.key, refreshed_at, len(urls)))


def add_urls(conn: sqlite3.Connection, site_key: str, urls: list[str]) -> None:
    """Kataloğa adres ekler (dizinle birlikte). `catalog_url`a yalnızca bu modül yazmalıdır;
    tabloya doğrudan yazılan satırlar uygulama yeniden açılana kadar dizinde görünmez."""
    rows = [(site_key, url, compact(slug_of(url))) for url in urls]
    with conn:
        conn.executemany("INSERT OR IGNORE INTO catalog_url (site, url, compact) VALUES (?,?,?)", rows)
        if db.has_fts(conn):
            conn.executemany("INSERT INTO catalog_fts (site, url, compact) VALUES (?,?,?)", rows)


def set_error(conn: sqlite3.Connection, site_key: str, error: str, touch: bool = False) -> None:
    """`touch`: hata olsa da katalog taze sayılsın (bozuk sitemap her aramada yeniden indirilmesin)."""
    with conn:
        conn.execute(
            "INSERT INTO catalog_state (site, error, refreshed_at) VALUES (?,?,?) "
            "ON CONFLICT(site) DO UPDATE SET error=excluded.error, "
            "refreshed_at=COALESCE(excluded.refreshed_at, refreshed_at)",
            (site_key, error, time.time() if touch else None))


def seed_from_bundle(conn: sqlite3.Connection, path: Path | None = None) -> None:
    """Uygulamayla gelen katalog, ilk aramanın liste indirmeyi beklememesini sağlar."""
    path = path or BUNDLE_PATH
    if not path.exists():
        return
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            bundle = json.load(stream)
    except (OSError, ValueError):
        return  # Bozuk paket: uygulama sitemap'lerden kendisi kurar.
    for key, urls in bundle.get("sites", {}).items():
        site = SITES_BY_KEY.get(key)
        if site and not has_urls(conn, key):
            replace_urls(conn, site, {url for url in urls if keep_url(site, url)}, bundle.get("created_at", 0))


def write_bundle(conn: sqlite3.Connection, path: Path | None = None,
                 extra: dict[str, list[str]] | None = None) -> dict[str, int]:
    """`packaging/katalog_paketle.py` tarafından kullanılır."""
    path = path or BUNDLE_PATH
    sites: dict[str, list[str]] = {key: sorted(urls) for key, urls in (extra or {}).items()}
    for row in conn.execute("SELECT site, url FROM catalog_url ORDER BY site, url"):
        if row["site"] not in (extra or {}):
            sites.setdefault(row["site"], []).append(row["url"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as stream:
        json.dump({"created_at": time.time(), "sites": sites}, stream, ensure_ascii=False)
    return {key: len(urls) for key, urls in sites.items()}


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_FTS_MIN = 3  # Trigram dizini 3 ve daha uzun parçalarda kullanılabilir


def _use_fts(conn: sqlite3.Connection, needle: str) -> bool:
    # Trigram dizini `ESCAPE` içeren LIKE'ı desteklemez (tüm tabloyu tarar). `compact` değerleri ve
    # aranan parçalar yalnızca harf/rakamdır; kaçış gerekmez. Başka bir şey gelirse dizinsiz yola düşer.
    return len(needle) >= _FTS_MIN and needle.isascii() and needle.isalnum() and db.has_fts(conn)


def _rows_containing(conn: sqlite3.Connection, site_key: str | None, needle: str) -> list[sqlite3.Row]:
    """`compact` içinde `needle` geçen katalog satırları. Mümkünse trigram dizini kullanılır."""
    if _use_fts(conn, needle):
        sql, pattern = "SELECT url, compact FROM catalog_fts WHERE compact LIKE ?", f"%{needle}%"
    else:
        sql, pattern = "SELECT url, compact FROM catalog_url WHERE compact LIKE ? ESCAPE '\\'", f"%{_escape_like(needle)}%"
    if site_key:
        return conn.execute(sql + " AND site=?", (pattern, site_key)).fetchall()
    return conn.execute(sql, (pattern,)).fetchall()


def _rows_with_any(conn: sqlite3.Connection, site_key: str | None, needles: list[str]) -> list[sqlite3.Row]:
    if len(needles) == 1:
        return _rows_containing(conn, site_key, needles[0])
    seen: dict[str, sqlite3.Row] = {}
    for needle in needles:  # OR sanal tabloda dizine inmez; sorgular ayrı yapılıp birleştirilir.
        for row in _rows_containing(conn, site_key, needle):
            seen.setdefault(row["url"], row)
    return list(seen.values())


def _ranked(rows: list[sqlite3.Row], query: ParsedQuery) -> list[sqlite3.Row]:
    """Tüm model sözcüklerini içeren ve en kısa (en özgül) adres önce gelir."""
    kept = [row for row in rows if query.matches(row["compact"]) and brand_compatible(row["compact"], query.brand)]
    return sorted(kept, key=lambda row: (-sum(word in row["compact"] for word in query.words), len(row["compact"]),
                                         row["url"]))


def find_urls(conn: sqlite3.Connection, site_key: str, query: ParsedQuery, limit: int | None = None) -> list[str]:
    needles = query.required or ([query.brand] if query.brand else [])
    if not needles:
        return []
    if limit is None:
        limit = config.SEARCH.candidates_for_code if query.has_code else config.SEARCH.candidates_for_name
    if query.required:
        rows = _ranked(_rows_with_any(conn, site_key, needles), query)
    else:
        rows = sorted(_rows_with_any(conn, site_key, needles), key=lambda row: (len(row["compact"]), row["url"]))
    return [row["url"] for row in rows][:limit]


def find_reference(conn: sqlite3.Connection, site_key: str, reference: str, limit: int = 1) -> list[str]:
    rows = sorted(_rows_containing(conn, site_key, compact(reference)), key=lambda row: (len(row["compact"]), row["url"]))
    return [row["url"] for row in rows[:limit]]


def nearest_urls(conn: sqlite3.Connection, site_key: str, brand: str, code: str,
                 limit: int | None = None) -> list[str]:
    """Aynı markada model kodu en yakın ürünler. Aranan modelin kendisi dışarıda kalır."""
    limit = config.SEARCH.nearest_per_site if limit is None else limit
    minimum = max(3, len(code) // 2)  # Kod ailesi: `swr`, `ga2100`, `t13742`
    # Ortak başlangıcı `minimum` olan her adres `code[:minimum]` içerir: önce dizinle bu aile
    # süzülür, pahalı benzerlik puanı yalnızca adaylara hesaplanır (eski sürüm markanın tüm
    # adreslerini puanlıyordu).
    rows = [row for row in _rows_containing(conn, site_key, code[:minimum]) if brand in row["compact"]]
    scored = []
    for row in rows:
        if code in row["compact"]:
            continue
        shared, similarity = code_closeness(code, row["compact"])
        if shared >= minimum:
            scored.append((-shared, -similarity, len(row["compact"]), row["url"]))
    return [url for *_, url in sorted(scored)[:limit]]


def count_sellers(conn: sqlite3.Connection, needle: str) -> int:
    if _use_fts(conn, needle):
        return conn.execute("SELECT COUNT(DISTINCT site) FROM catalog_fts WHERE compact LIKE ?",
                            (f"%{needle}%",)).fetchone()[0]
    return conn.execute("SELECT COUNT(DISTINCT site) FROM catalog_url WHERE compact LIKE ? ESCAPE '\\'",
                        (f"%{_escape_like(needle)}%",)).fetchone()[0]


def suggestions(conn: sqlite3.Connection, text: str, limit: int = 7) -> list[str]:
    """Yazarken gösterilen öneriler; ağ isteği yapmaz."""
    query = parse_query(text)
    needles = query.required or ([query.brand] if query.brand else [])
    if not needles or max(len(n) for n in needles) < 2:
        return []
    rows = _ranked(_rows_with_any(conn, None, needles), query) if query.required else \
        sorted(_rows_with_any(conn, None, needles), key=lambda row: (len(row["compact"]), row["url"]))
    seen, result = set(), []
    for row in rows[:300]:
        label = slug_label(slug_of(row["url"]))
        marker = compact(label)
        if marker not in seen:
            seen.add(marker)
            result.append(label)
        if len(result) == limit:
            break
    return result
