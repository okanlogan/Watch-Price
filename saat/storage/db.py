"""SQLite: şema, sürüm yükseltme ve arşiv yazma/okuma işlemleri. Ağ yok.

Arşiv kaydı yalnızca kullanıcı sildiğinde silinir. Aynı saat yeniden aranırsa mevcut
kayda yeni bir tarama eklenir, eski fiyatlar da kalır (fiyat geçmişi).

Bütünlük kuralları şemada da korunur: fiyat negatif olamaz, stok durumu üç değerden
biridir, silinen aramanın taramaları ve teklifleri birlikte silinir (ON DELETE CASCADE).
"""
import json
import sqlite3
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .. import config

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS search (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    query TEXT NOT NULL,
    brand TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run (
    id INTEGER PRIMARY KEY,
    search_id INTEGER NOT NULL REFERENCES search(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS run_search ON run(search_id);
CREATE TABLE IF NOT EXISTS run_site (
    run_id INTEGER NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    site TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (run_id, site)
);
CREATE TABLE IF NOT EXISTS offer (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    site TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    brand TEXT,
    reference TEXT,
    gtin TEXT,
    price_kurus INTEGER NOT NULL CHECK (price_kurus >= 0),
    availability TEXT NOT NULL CHECK (availability IN ('in_stock', 'out_of_stock', 'unknown')),
    fetched_at TEXT NOT NULL,
    nearest INTEGER NOT NULL DEFAULT 0,
    UNIQUE (run_id, url)
);
CREATE TABLE IF NOT EXISTS catalog_url (
    site TEXT NOT NULL,
    url TEXT NOT NULL,
    compact TEXT NOT NULL,
    PRIMARY KEY (site, url)
);
CREATE TABLE IF NOT EXISTS catalog_state (
    site TEXT PRIMARY KEY,
    refreshed_at REAL,
    url_count INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE TABLE IF NOT EXISTS page_cache (
    url TEXT PRIMARY KEY,
    fetched_at REAL NOT NULL,
    data TEXT
);
CREATE TABLE IF NOT EXISTS setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

NO_PRICE = 0  # offer.price_kurus: fiyat okunamadı, yalnızca bağlantı var
CACHE_MISS = object()
_AVAILABILITY = {"in_stock", "out_of_stock", "unknown"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | None = None, cache_kib: int = 2048) -> sqlite3.Connection:
    """`cache_kib`: bağlantı başına sayfa önbelleği. Çok sayıda kısa ömürlü bağlantı açılan
    yerlerde küçük tutulur; her bağlantı kendi önbelleğini ayırır ve bellek toplanır."""
    path = Path(path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, factory=Connection)
    conn.execute(f"PRAGMA cache_size=-{int(cache_kib)}")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")  # WAL ile güvenli; her işlemde fsync beklemez
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


# Katalog için trigram tam metin dizini: `LIKE '%ga2100%'` aramaları tüm tabloyu taramaz.
# SQLite 3.34+ gerekir; yoksa uygulama dizinsiz (daha yavaş) aramaya düşer.
FTS_SCHEMA = ("CREATE VIRTUAL TABLE IF NOT EXISTS catalog_fts USING fts5("
              "compact, site UNINDEXED, url UNINDEXED, tokenize='trigram', detail='none')")


class Connection(sqlite3.Connection):
    """Bağlantı başına küçük önbellek (ör. dizin var mı) tutabilmek için."""
    fts: bool = False


def has_fts(conn: sqlite3.Connection) -> bool:
    """Katalog dizini var mı? Sonuç bağlantıda saklanır; sık aramalarda ek sorgu atılmaz."""
    if getattr(conn, "fts", False):
        return True
    found = conn.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_fts'").fetchone() is not None
    if found and isinstance(conn, Connection):
        conn.fts = True  # Yalnızca "var" saklanır: dizin sonradan kurulursa yeniden bakılır.
    return found


def _ensure_fts(conn: sqlite3.Connection) -> None:
    try:
        conn.execute(FTS_SCHEMA)
    except sqlite3.OperationalError:  # fts5 veya trigram yok
        return
    counts = conn.execute("SELECT (SELECT COUNT(*) FROM catalog_url), (SELECT COUNT(*) FROM catalog_fts)").fetchone()
    if counts[0] != counts[1]:  # Eski arşiv veya yarım kalmış yenileme: dizin baştan kurulur.
        conn.execute("DELETE FROM catalog_fts")
        conn.execute("INSERT INTO catalog_fts (compact, site, url) SELECT compact, site, url FROM catalog_url")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def init(path: Path | None = None) -> None:
    conn = connect(path)
    try:
        with conn:
            conn.executescript(SCHEMA)
            # Önceki sürümlerden kalan arşivler bozulmadan yükseltilir.
            if "nearest" not in _columns(conn, "offer"):
                conn.execute("ALTER TABLE offer ADD COLUMN nearest INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS offer_run_nearest ON offer(run_id, nearest)")
            _ensure_fts(conn)
            # Uygulama tarama sırasında kapandıysa o taramalar yarım kalmıştır.
            conn.execute("UPDATE run SET status='interrupted', finished_at=? WHERE status='running'", (now_iso(),))
            conn.execute("UPDATE run_site SET status='error', note='Tarama yarım kaldı' "
                         "WHERE status IN ('waiting', 'searching')")
            conn.execute("DELETE FROM page_cache WHERE fetched_at < ?", (time.time() - config.PAGE_CACHE_SECONDS,))
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    finally:
        conn.close()


def integrity_report(conn: sqlite3.Connection) -> dict:
    """Stres ve kaos testleri için: veritabanı bozuldu mu, tutarsız kayıt var mı?"""
    return {
        "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
        "foreign_key_errors": len(conn.execute("PRAGMA foreign_key_check").fetchall()),
        "orphan_offers": conn.execute(
            "SELECT COUNT(*) FROM offer WHERE run_id NOT IN (SELECT id FROM run)").fetchone()[0],
        "bad_prices": conn.execute("SELECT COUNT(*) FROM offer WHERE price_kurus < 0").fetchone()[0],
        "running_runs": conn.execute("SELECT COUNT(*) FROM run WHERE status='running'").fetchone()[0],
        "unfinished_sites": conn.execute(
            "SELECT COUNT(*) FROM run_site JOIN run ON run.id = run_site.run_id "
            "WHERE run.status != 'running' AND run_site.status IN ('waiting', 'searching')").fetchone()[0],
    }


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM setting WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO setting (key, value) VALUES (?,?)", (key, value))


def cached_page(conn: sqlite3.Connection, url: str):
    """Geçerli önbellek yoksa `CACHE_MISS`; ürün verisi olmayan sayfa için `None` döner."""
    row = conn.execute("SELECT fetched_at, data FROM page_cache WHERE url=?", (url,)).fetchone()
    if row is None or time.time() - row["fetched_at"] > config.PAGE_CACHE_SECONDS:
        return CACHE_MISS
    try:
        return json.loads(row["data"]) if row["data"] else None
    except ValueError:  # Bozuk kayıt önbellek yokmuş gibi sayılır.
        return CACHE_MISS


def store_page(conn: sqlite3.Connection, url: str, page) -> None:
    conn.execute("INSERT OR REPLACE INTO page_cache (url, fetched_at, data) VALUES (?,?,?)",
                 (url, time.time(), json.dumps(asdict(page), ensure_ascii=False) if page else None))


def delete_search(conn: sqlite3.Connection, search_id: int) -> None:
    """Araştırmayı tüm taramalarıyla siler."""
    runs = "(SELECT id FROM run WHERE search_id=?)"
    conn.execute(f"DELETE FROM offer WHERE run_id IN {runs}", (search_id,))
    conn.execute(f"DELETE FROM run_site WHERE run_id IN {runs}", (search_id,))
    conn.execute("DELETE FROM run WHERE search_id=?", (search_id,))
    conn.execute("DELETE FROM search WHERE id=?", (search_id,))


def get_or_create_search(conn: sqlite3.Connection, key: str, query: str, brand: str | None) -> int:
    row = conn.execute("SELECT id FROM search WHERE key=?", (key,)).fetchone()
    if row:
        conn.execute("UPDATE search SET updated_at=?, query=?, brand=COALESCE(?, brand) WHERE id=?",
                     (now_iso(), query, brand, row["id"]))
        return row["id"]
    stamp = now_iso()
    cursor = conn.execute(
        "INSERT INTO search (key, query, brand, created_at, updated_at) VALUES (?,?,?,?,?)",
        (key, query, brand, stamp, stamp))
    return cursor.lastrowid


def start_run(conn: sqlite3.Connection, search_id: int, site_keys: list[str]) -> int:
    run_id = conn.execute("INSERT INTO run (search_id, started_at, status) VALUES (?,?, 'running')",
                          (search_id, now_iso())).lastrowid
    conn.executemany("INSERT INTO run_site (run_id, site, status) VALUES (?,?, 'waiting')",
                     [(run_id, key) for key in site_keys])
    return run_id


def active_run(conn: sqlite3.Connection, search_id: int) -> int | None:
    row = conn.execute("SELECT id FROM run WHERE search_id=? AND status='running'", (search_id,)).fetchone()
    return row["id"] if row else None


def active_run_id(conn: sqlite3.Connection, run_id: int) -> bool:
    return conn.execute("SELECT 1 FROM run WHERE id=? AND status='running'", (run_id,)).fetchone() is not None


def finish_run(conn: sqlite3.Connection, run_id: int, status: str = "done") -> None:
    conn.execute("UPDATE run SET status=?, finished_at=? WHERE id=?", (status, now_iso(), run_id))
    # Bitmiş taramada "aranıyor" durumunda site kalmasın.
    conn.execute("UPDATE run_site SET status='error', note=COALESCE(note, 'Tarama yarım kaldı') "
                 "WHERE run_id=? AND status IN ('waiting', 'searching')", (run_id,))


def set_site_status(conn: sqlite3.Connection, run_id: int, site: str, status: str,
                    note: str | None = None) -> None:
    conn.execute("UPDATE run_site SET status=?, note=? WHERE run_id=? AND site=?",
                 (status, note, run_id, site))


def _offer_row(run_id: int, site: str, page, nearest: bool, stamp: str) -> tuple:
    availability = page.availability if page.availability in _AVAILABILITY else "unknown"
    price = page.price_kurus if isinstance(page.price_kurus, int) and page.price_kurus >= 0 else NO_PRICE
    return (run_id, site, page.url, (page.title or page.url)[:300], page.brand, page.reference, page.gtin,
            price, availability, stamp, int(nearest))


_INSERT_OFFER = ("INSERT OR REPLACE INTO offer (run_id, site, url, title, brand, reference, gtin,"
                 " price_kurus, availability, fetched_at, nearest) VALUES (?,?,?,?,?,?,?,?,?,?,?)")


def add_offer(conn: sqlite3.Connection, run_id: int, site: str, page, nearest: bool = False) -> None:
    """`nearest`: aranan model değil, stokta olan en yakın model."""
    conn.execute(_INSERT_OFFER, _offer_row(run_id, site, page, nearest, now_iso()))


def add_offers(conn: sqlite3.Connection, run_id: int, site: str, pages: Iterable, nearest: bool = False) -> int:
    """Toplu yazma: tek `executemany`, çağıran tek işlemde (transaction) tutar."""
    stamp = now_iso()
    rows = [_offer_row(run_id, site, page, nearest, stamp) for page in pages]
    if rows:
        conn.executemany(_INSERT_OFFER, rows)
    return len(rows)


def run_offers(conn: sqlite3.Connection, run_id: int, nearest: bool = False) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM offer WHERE run_id=? AND nearest=? ORDER BY price_kurus",
                        (run_id, int(nearest))).fetchall()


def run_prices(conn: sqlite3.Connection, run_id: int) -> dict[str, int]:
    return {row["url"]: row["price_kurus"] for row in conn.execute(
        "SELECT url, price_kurus FROM offer WHERE run_id=? AND price_kurus<>?", (run_id, NO_PRICE))}
