"""FastAPI arayüzü: arama, sonuçlar, arşiv ve satıcı listesi.

Bu katman yalnızca HTTP ve şablonlarla ilgilenir; iş mantığı `service/`, veri `storage/`,
ağ `scraper/` içindedir.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..core.query import ParsedQuery, parse_query
from ..core.sites import SITES
from ..scraper.client import AsyncScraper
from ..service import archive, catalog_sync, search, similar
from ..storage import catalog_repo, db
from .render import BASE, THEME_KEY as _THEME_KEY, THEMES as _THEMES, configure

log = logging.getLogger("saatapp.web")

templates = Jinja2Templates(directory=BASE / "templates")
configure(templates.env)

_tasks: set[asyncio.Task] = set()
_search_tasks: dict[int, asyncio.Task] = {}


def _track(task: asyncio.Task) -> None:
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    conn = db.connect()
    try:
        catalog_repo.seed_from_bundle(conn)
    finally:
        conn.close()
    app.state.scraper = AsyncScraper()
    # Arka plan aramaları tek bir bağlantıyı paylaşır. Hepsi aynı olay döngüsünde çalışır ve
    # işlemler (transaction) arasında `await` yoktur; bu yüzden güvenlidir. Arama başına ayrı
    # bağlantı, eşzamanlı 240 aramada ~490 MB sayfa önbelleği demekti.
    app.state.search_conn = db.connect(cache_kib=8192)
    app.state.search_gate = search.SearchGate()
    _track(asyncio.create_task(_refresh_catalogs(app)))
    yield
    for task in list(_tasks):
        task.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
    await app.state.scraper.aclose()
    app.state.search_conn.close()


app = FastAPI(title="Saat Karşılaştırma", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


async def _refresh_catalogs(app: FastAPI) -> None:
    """Eskimiş kataloglar arka planda yenilenir; aramalar bunu beklemez."""
    conn = db.connect()
    try:
        scraper = app.state.scraper
        await asyncio.gather(*(scraper.warm(site.home) for site in SITES), return_exceptions=True)
        await asyncio.gather(*(catalog_sync.ensure_fresh(conn, scraper, site) for site in SITES),
                             return_exceptions=True)
    finally:
        conn.close()


async def _run_in_background(app: FastAPI, run_id: int, query: ParsedQuery, use_cache: bool) -> None:
    conn = app.state.search_conn
    try:
        await search.run_search(conn, app.state.scraper, run_id, query, use_cache=use_cache,
                                gate=app.state.search_gate)
    except Exception:
        # Son savunma hattı: run_search kendi finish_run'ına ulaşamadan patlarsa tarama "running" kalmaz.
        # Hata günlüğe yazılır; yeniden fırlatılmaz (sahipsiz görev hatası olarak konsola dökülmesin).
        log.exception("Arka plan araması çöktü (run_id=%s)", run_id)
        with conn:
            if db.active_run_id(conn, run_id):
                db.finish_run(conn, run_id, "error")


def _start_run(request: Request, search_id: int, query: ParsedQuery, use_cache: bool = True) -> None:
    conn = db.connect()
    try:
        with conn:
            if db.active_run(conn, search_id):
                return
            run_id = db.start_run(conn, search_id, [site.key for site in SITES])
        stale = any(not catalog_repo.is_fresh(conn, site.key) for site in SITES)
    finally:
        conn.close()
    task = asyncio.create_task(_run_in_background(request.app, run_id, query, use_cache))
    _track(task)
    _search_tasks[search_id] = task
    task.add_done_callback(lambda _: _search_tasks.pop(search_id, None))
    if stale:
        _track(asyncio.create_task(_refresh_catalogs(request.app)))


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    conn = db.connect()
    try:
        recent = archive.archive_entries(conn, limit=6)
        total = conn.execute("SELECT COUNT(*) c FROM search").fetchone()["c"]
    finally:
        conn.close()
    return templates.TemplateResponse(request, "home.html", {
        "recent": recent, "total": total, "site_count": len(SITES), "active": "home"})


@app.get("/katalog-durumu", response_class=HTMLResponse)
def catalog_status(request: Request):
    """Uygulamayla gelen katalog yoksa ilk açılışta gösterilir; bitince kendini kaldırır."""
    conn = db.connect()
    try:
        ready = conn.execute("SELECT COUNT(*) c FROM catalog_state WHERE refreshed_at IS NOT NULL "
                             "OR error IS NOT NULL").fetchone()["c"]
    finally:
        conn.close()
    return templates.TemplateResponse(request, "_catalog_status.html", {
        "ready": min(ready, len(SITES)), "total": len(SITES)})


@app.get("/oneri", response_class=HTMLResponse)
def suggest(request: Request, q: str = ""):
    conn = db.connect()
    try:
        items = catalog_repo.suggestions(conn, q)
    finally:
        conn.close()
    return templates.TemplateResponse(request, "_suggestions.html", {"items": items})


@app.post("/ara")
async def start_search(request: Request, q: str = Form("")):
    query = parse_query(q)
    if not query.key:
        return RedirectResponse("/", status_code=303)
    conn = db.connect()
    try:
        with conn:
            search_id = db.get_or_create_search(conn, query.key, query.raw, query.brand)
    finally:
        conn.close()
    _start_run(request, search_id, query)
    return RedirectResponse(f"/arastirma/{search_id}", status_code=303)


def _detail(search_id: int) -> tuple[dict, ParsedQuery]:
    conn = db.connect()
    try:
        row = conn.execute("SELECT query FROM search WHERE id=?", (search_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Bu araştırma bulunamadı")
        query = parse_query(row["query"])
        return archive.search_detail(conn, search_id, query.required), query
    finally:
        conn.close()


@app.get("/arastirma/{search_id}", response_class=HTMLResponse)
def research_page(request: Request, search_id: int):
    detail, query = _detail(search_id)
    return templates.TemplateResponse(request, "research.html", {**detail, "query": query, "active": "archive"})


@app.get("/arastirma/{search_id}/sonuclar", response_class=HTMLResponse)
def research_results(request: Request, search_id: int):
    detail, query = _detail(search_id)
    return templates.TemplateResponse(request, "_results.html", {**detail, "query": query})


@app.get("/arastirma/{search_id}/benzer", response_class=HTMLResponse)
def similar_watches(request: Request, search_id: int):
    detail, query = _detail(search_id)
    titles = [product.title for product in detail["products"]]
    conn = db.connect()
    try:
        result = similar.find_similar(conn, query.raw, titles)
    finally:
        conn.close()
    return templates.TemplateResponse(request, "_similar.html", {"result": result})


@app.post("/arastirma/{search_id}/yenile")
async def refresh_research(request: Request, search_id: int):
    _, query = _detail(search_id)
    _start_run(request, search_id, query, use_cache=False)
    return RedirectResponse(f"/arastirma/{search_id}", status_code=303)


def _is_same_origin(request: Request) -> bool:
    """Başka bir web sitesi yerel sunucuya istek gönderip arşivi silemesin."""
    origin = request.headers.get("origin")
    return not origin or urlsplit(origin).netloc == request.headers.get("host")


@app.post("/arastirma/{search_id}/sil")
async def delete_research(request: Request, search_id: int):
    if not _is_same_origin(request):
        raise HTTPException(403, "İzin verilmedi")
    task = _search_tasks.get(search_id)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    conn = db.connect()
    try:
        with conn:
            db.delete_search(conn, search_id)
    finally:
        conn.close()
    if request.headers.get("hx-request"):
        return Response(status_code=200)
    return RedirectResponse("/arsiv", status_code=303)


@app.post("/tema")
async def set_theme(request: Request, tema: str = Form("")):
    if not _is_same_origin(request):
        raise HTTPException(403, "İzin verilmedi")
    if tema not in _THEMES:
        raise HTTPException(400, "Geçersiz tema")
    conn = db.connect()
    try:
        with conn:
            db.set_setting(conn, _THEME_KEY, tema)
    finally:
        conn.close()
    return Response(status_code=204)


@app.get("/arsiv", response_class=HTMLResponse)
def archive_page(request: Request):
    conn = db.connect()
    try:
        entries = archive.archive_entries(conn)
    finally:
        conn.close()
    return templates.TemplateResponse(request, "archive.html", {"entries": entries, "active": "archive"})


@app.get("/saticilar", response_class=HTMLResponse)
def sellers(request: Request):
    conn = db.connect()
    try:
        state = {row["site"]: row for row in conn.execute("SELECT * FROM catalog_state")}
    finally:
        conn.close()
    return templates.TemplateResponse(request, "sellers.html", {"sites": SITES, "state": state, "active": "sellers"})
