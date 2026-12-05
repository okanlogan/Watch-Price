"""Türkçe metin, slug ve fiyat normalleştirme. Saf fonksiyonlar; ağ ve veritabanı yok."""
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from functools import lru_cache

_TURKISH = str.maketrans({"ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
                          "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c"})
_NON_ALNUM = re.compile(r"[^a-z0-9]")
# Metindeki ilk sayı: "Fiyat: 1.250,00 TL (%10 indirim)" -> "1.250,00"
_NUMBER = re.compile(r"-?\d[\d.,\s ]*")


def fold(text: str) -> str:
    """Küçük harfe indirir ve aksanları atar. `KONYALI`, `konyalı` ve `konyali` aynı olur."""
    text = (text or "").translate(_TURKISH)
    if text.isascii():  # Hızlı yol: adreslerin ve kodların neredeyse tamamı ASCII
        return text.lower()
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


@lru_cache(maxsize=32768)
def compact(text: str) -> str:
    """Yalnızca harf ve rakam bırakır. `GA-2100RL-1ADR` -> `ga2100rl1adr`.

    Aynı başlık ve adresler bir aramada defalarca sıkıştırılır; sonuç önbellektedir (sınırlı boyut).
    """
    return _NON_ALNUM.sub("", fold(text))


def slug_of(url: str) -> str:
    return url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]


def parse_price_kurus(value) -> int | None:
    """Fiyatı kuruşa çevirir; kullanılamaz değerde `None`.

    `103400.00`, `23129.25`, `1.869,50`, `218.200`, `12 345,00 TL` ve `₺2.499,90`
    biçimlerini anlar. Negatif, sıfır veya sayı içermeyen değerler reddedilir.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value <= 0 or value != value or value in (float("inf"),):  # NaN/sonsuz
            return None
        value = repr(value) if isinstance(value, float) else str(value)
    match = _NUMBER.search(str(value))
    if not match or match.group().startswith("-"):
        return None
    text = re.sub(r"[\s ]", "", match.group()).rstrip(".,")
    if not text:
        return None
    if "," in text and "." in text:
        # Son görülen ayraç ondalıktır.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(".", "").replace(",", ".")
        if text.count(".") > 1:
            return None
    elif text.count(".") > 1 or re.fullmatch(r"\d{1,3}\.\d{3}", text):
        text = text.replace(".", "")  # Binlik ayraç: `218.200`
    try:
        kurus = int(Decimal(text) * 100)
    except InvalidOperation:
        return None
    return kurus if kurus > 0 else None


def format_price(kurus: int | None) -> str:
    """`21820000` -> `218.200 ₺`, `186950` -> `1.869,50 ₺`."""
    if kurus is None:
        return "-"
    lira, rest = divmod(kurus, 100)
    text = f"{lira:,}".replace(",", ".")
    return f"{text},{rest:02d} ₺" if rest else f"{text} ₺"
