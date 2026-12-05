"""Şablon ortamı ayarları. FastAPI gerektirmez; testler şablonları doğrudan işleyebilir."""
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core.references import brand_name
from ..core.sites import TRUST_LABELS
from ..core.textnorm import format_price
from ..storage import db

BASE = Path(__file__).parent
THEME_KEY = "tema"
THEMES = {"light", "dark"}
try:
    _LOCAL_TZ = ZoneInfo("Europe/Istanbul")
except ZoneInfoNotFoundError:  # Windows'ta tzdata kurulu olmayabilir.
    _LOCAL_TZ = datetime.now().astimezone().tzinfo


def local_time(value: str | None) -> str:
    if not value:
        return "-"
    return datetime.fromisoformat(value).astimezone(_LOCAL_TZ).strftime("%d.%m.%Y %H:%M")


def current_theme() -> str | None:
    """Tema veritabanında tutulur: uygulama her açılışta başka bir porta bağlanır ve
    tarayıcı depolaması porta göre ayrıldığından seçim orada kaybolurdu."""
    conn = db.connect()
    try:
        return db.get_setting(conn, THEME_KEY)
    except sqlite3.OperationalError:  # Veritabanı henüz kurulmadı
        return None
    finally:
        conn.close()


def configure(env) -> None:
    env.filters["price"] = format_price
    env.filters["localtime"] = local_time
    env.filters["brand"] = brand_name
    env.globals["trust_labels"] = TRUST_LABELS
    env.globals["current_theme"] = current_theme
