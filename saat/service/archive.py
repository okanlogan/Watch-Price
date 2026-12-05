"""Arşiv kayıtlarını ekranda gösterilecek biçime çevirir (okuma modeli)."""
import sqlite3
from urllib.parse import urlencode

from .. import config
from ..core import sites as site_registry
from ..core.compare import ProductView, group_offers
from ..core.query import code_closeness
from ..core.references import brand_name
from ..core.textnorm import compact
from ..storage import db

_FINISHED_STATUSES = {"done", "partial", "blocked", "error"}


def _sites():
    """Testler kayıt listesini değiştirebilsin diye her çağrıda okunur."""
    return site_registry.SITES, site_registry.SITES_BY_KEY


def manual_search_links(query_text: str, code: str | None) -> list[dict]:
    """Google üzerinden, kullanıcının kendi tarayıcısında açılan arama bağlantıları."""
    term = code.upper() if code else query_text

    def link(prefix: str) -> str:
        return "https://www.google.com/search?" + urlencode({"q": f"{prefix}{term}".strip()})

    first = query_text.split()[0] if query_text.split() else ""
    return [{"name": name, "url": link(f"site:{domain} ")} for name, domain in site_registry.MANUAL_SEARCH_SITES] + [
        {"name": "Tüm internette", "url": link(f"{first} " if code and first.upper() != term else "")}]


def build_products(conn: sqlite3.Connection, run_id: int, previous_run_id: int | None,
                   query_words: list[str], nearest: bool = False) -> list[ProductView]:
    previous = db.run_prices(conn, previous_run_id) if previous_run_id else {}
    return group_offers(db.run_offers(conn, run_id, nearest), _sites()[1], previous, query_words)


def nearest_products(conn: sqlite3.Connection, run_id: int, code: str | None) -> list[ProductView]:
    products = build_products(conn, run_id, None, [], nearest=True)
    if code:
        products.sort(key=lambda p: tuple(-value for value in code_closeness(code, compact(p.reference or p.title))))
    return products[:config.SEARCH.nearest_models_shown]


def search_detail(conn: sqlite3.Connection, search_id: int, query_words: list[str]) -> dict | None:
    search = conn.execute("SELECT * FROM search WHERE id=?", (search_id,)).fetchone()
    if search is None:
        return None
    runs = conn.execute("SELECT * FROM run WHERE search_id=? ORDER BY id DESC", (search_id,)).fetchall()
    run = runs[0] if runs else None
    # Son tarama fiyat bulamadıysa (site hatası, yeni başlamış tarama) son dolu tarama gösterilir.
    with_prices = {row["run_id"] for row in conn.execute(
        "SELECT DISTINCT run_id FROM offer WHERE price_kurus<>? AND run_id IN "
        "(SELECT id FROM run WHERE search_id=?)", (db.NO_PRICE, search_id))}
    any_offers = {row["run_id"] for row in conn.execute(
        "SELECT DISTINCT run_id FROM offer WHERE run_id IN (SELECT id FROM run WHERE search_id=?)", (search_id,))}
    shown = next((r for r in runs if r["id"] in with_prices), None) or \
        next((r for r in runs if r["id"] in any_offers), None)
    earlier = [r for r in runs if shown and r["id"] < shown["id"] and r["id"] in with_prices]
    products = build_products(conn, shown["id"], earlier[0]["id"] if earlier else None,
                              query_words) if shown else []
    statuses = {row["site"]: row for row in conn.execute(
        "SELECT * FROM run_site WHERE run_id=?", (run["id"],))} if run else {}
    site_rows = []
    for site in _sites()[0]:
        row = statuses.get(site.key)
        if row:
            site_rows.append({"name": site.name, "status": row["status"], "note": row["note"]})
    finished = sum(site["status"] in _FINISHED_STATUSES for site in site_rows)
    code = next((word for word in query_words if any(c.isdigit() for c in word)), None)
    nearest = nearest_products(conn, shown["id"], code) if shown else []
    return {"search": search, "run": run, "shown_run": shown, "run_count": len(runs),
            "products": products, "sites": site_rows, "sites_finished": finished,
            "running": bool(run and run["status"] == "running"),
            "target_available": any(product.best for product in products),
            "nearest": nearest, "manual_links": manual_search_links(search["query"], code)}


def _chunks(values: list, size: int = 500):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def archive_entries(conn: sqlite3.Connection, limit: int | None = None) -> list[dict]:
    """Tüm geçmiş aramalar, en son güncellenen önce.

    Eski sürüm her arama için ayrı sorgular ve ayrı gruplama yapıyordu (N+1). Burada son
    taramalar, tarama sayıları ve teklifler toplu sorgularla okunur; gruplama aynıdır.
    """
    sql = "SELECT * FROM search ORDER BY updated_at DESC, id DESC"
    searches = conn.execute(sql + (" LIMIT ?" if limit else ""), (limit,) if limit else ()).fetchall()
    ids = [row["id"] for row in searches]
    latest: dict[int, int] = {}
    run_counts: dict[int, int] = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        for row in conn.execute(f"SELECT search_id, COUNT(*) c FROM run WHERE search_id IN ({marks}) "
                                "GROUP BY search_id", chunk):
            run_counts[row["search_id"]] = row["c"]
        for row in conn.execute(f"SELECT search_id, MAX(id) run_id FROM run WHERE search_id IN ({marks}) "
                                "AND EXISTS (SELECT 1 FROM offer WHERE offer.run_id = run.id) GROUP BY search_id",
                                chunk):
            latest[row["search_id"]] = row["run_id"]
    offers: dict[int, list] = {}
    run_ids = list(latest.values())
    for chunk in _chunks(run_ids):
        marks = ",".join("?" * len(chunk))
        for row in conn.execute(f"SELECT * FROM offer WHERE run_id IN ({marks}) AND nearest=0 "
                                "ORDER BY run_id, price_kurus", chunk):
            offers.setdefault(row["run_id"], []).append(row)
    sites_by_key = _sites()[1]
    entries = []
    for search in searches:
        best, models, sellers = None, 0, 0
        run_id = latest.get(search["id"])
        if run_id is not None:
            products = group_offers(offers.get(run_id, []), sites_by_key)
            models = len(products)
            sellers = len({o.site_key for p in products for o in p.offers})
            prices = [p.best_kurus for p in products if p.best_kurus]
            best = min(prices) if prices else None
        entries.append({"id": search["id"], "query": search["query"],
                        "brand": brand_name(search["brand"]) if search["brand"] else None,
                        "created_at": search["created_at"], "updated_at": search["updated_at"],
                        "run_count": run_counts.get(search["id"], 0), "best_kurus": best, "models": models,
                        "sellers": sellers})
    return entries
