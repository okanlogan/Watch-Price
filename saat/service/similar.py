"""Kullanıcı isterse gösterilen benzer saat önerileri.

Öneriler elle derlenmiş stil gruplarıdır: bir saat, adı veya modeline göre bir gruba
düşer, gruptaki alternatifler önerilir. Görsel veya teknik karşılaştırma yapılmaz.
"""
import sqlite3
from dataclasses import dataclass

from ..storage.catalog_repo import count_sellers
from ..core.textnorm import compact


@dataclass(frozen=True)
class Alternative:
    name: str  # Aramada kullanılır
    needle: str  # Katalogda aranacak sıkıştırılmış ad veya kod
    why: str


@dataclass(frozen=True)
class Style:
    label: str
    triggers: tuple[str, ...]
    alternatives: tuple[Alternative, ...]


STYLES: tuple[Style, ...] = (
    Style("Dikdörtgen kasalı klasik saatler", ("cartiertank", "tankmust", "tankfrancaise", "tanklouis", "reverso", "tankanglaise", "ardmore", "dolcevita", "swr0"), (
        Alternative("Seiko Essentials SWR049", "swr049", "Dikdörtgen kasa ve sade kadran"),
        Alternative("Longines DolceVita", "dolcevita", "Dikdörtgen kasalı, zarif İsviçre saati"),
        Alternative("Hamilton American Classic Ardmore", "ardmore", "Art deco esintili dikdörtgen kasa"),
        Alternative("Casio LTP-V007", "ltpv007", "Aynı biçimin ekonomik yorumu"),
        Alternative("Casio MTP-V007", "mtpv007", "Aynı biçimin ekonomik erkek modeli"),
    )),
    Style("Dalgıç saatleri", ("submariner", "seamaster", "blackbay", "fiftyfathoms", "superocean", "seadweller", "gmtmaster", "hydroconquest", "seastar"), (
        Alternative("Tissot Seastar", "seastar", "Döner bezel ve dalgıç stili"),
        Alternative("Longines HydroConquest", "hydroconquest", "Klasik dalgıç tasarımı"),
        Alternative("Citizen Promaster", "promaster", "Dayanıklı dalgıç serisi"),
        Alternative("Seiko SRPD", "srpd", "Seiko 5 Sports dalgıç görünümü"),
        Alternative("Casio MDV-106", "mdv106", "Dalgıç stilinin ekonomik yorumu"),
    )),
    Style("Entegre kordonlu spor klasikler", ("royaloak", "nautilus", "aquanaut", "overseas", "prx", "ga2100"), (
        Alternative("Tissot PRX", "prx", "Entegre kordon ve köşeli kasa hissi"),
        Alternative("Casio GA-2100", "ga2100", "Sekizgen kasa, çok daha sportif"),
        Alternative("Citizen Tsuyosa", "tsuyosa", "Renkli kadranlı entegre kordon"),
    )),
    Style("Yarış kronografları", ("daytona", "speedmaster", "carrera", "elprimero", "intramatic"), (
        Alternative("Hamilton Intra-Matic", "intramatic", "Retro kronograf çizgisi"),
        Alternative("Seiko Speedtimer", "speedtimer", "Takimetre bezelli kronograf"),
        Alternative("Tissot PRS 516", "prs516", "Yarış esintili kronograf"),
        Alternative("Casio Edifice", "edifice", "Ekonomik sportif kronograf"),
    )),
    Style("Pilot saatleri", ("iwcpilot", "bigpilot", "navitimer", "bigcrown", "flieger", "khakiaviation"), (
        Alternative("Hamilton Khaki Aviation", "khakiaviation", "Okunaklı pilot kadranı"),
        Alternative("Longines Spirit", "longinesspirit", "Havacılık mirası"),
        Alternative("Citizen Nighthawk", "nighthawk", "Sürgülü cetvel bezeli"),
    )),
    Style("Saha saatleri", ("explorer", "airking", "khakifield", "snk80"), (
        Alternative("Hamilton Khaki Field", "khakifield", "Askeri saha saati çizgisi"),
        Alternative("Seiko SNK", "snk", "Sade, ekonomik otomatik saha saati"),
    )),
    Style("Sade yuvarlak klasikler", ("calatrava", "portofino", "portugieser", "saxonia", "villeret", "ballonbleu", "bambino", "presage"), (
        Alternative("Seiko Presage", "presage", "Zarif kadranlı otomatik klasik"),
        Alternative("Orient Bambino", "bambino", "Klasik kubbeli kadran"),
        Alternative("Tissot Gentleman", "gentleman", "Günlük kullanımlık klasik"),
        Alternative("Frederique Constant Slimline", "slimline", "İnce kasalı klasik"),
    )),
)


def find_similar(conn: sqlite3.Connection, query: str, titles: list[str]) -> dict | None:
    """Sorgu veya bulunan ürünlerin adı bir stil grubuna düşmüyorsa `None` döner."""
    haystack = compact(" ".join([query, *titles]))
    style = next((s for s in STYLES if any(trigger in haystack for trigger in s.triggers)), None)
    if style is None:
        return None
    query_key = compact(query)
    items = []
    for alternative in style.alternatives:
        if alternative.needle in query_key:
            continue  # Kullanıcının zaten aradığı model
        items.append({"name": alternative.name, "why": alternative.why,
                      "sellers": count_sellers(conn, alternative.needle)})
    # Satıcılarda bulunanlar önce gelir; sıra içinde liste düzeni korunur.
    items.sort(key=lambda item: not item["sellers"])
    return {"label": style.label, "items": items}
