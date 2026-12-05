"""Marka tanıma ve saat referansı (model kodu) çıkarma.

Siteler `sku` alanını farklı kullanır: Konyalı Saat `L37823987`, Kuzey Saat
`L3.782.4.76.9 EAN:7612356206314`, Ersa Saat ise kendi iç kodu `SA10002.230039`
yazar. Bu yüzden referans, bilinen biçimlere göre birkaç alandan aranır.
Biçimi bilinmeyen markalarda son çare olarak ilan başlığı taranır (Watch Price
Checker prototipinden alınan genel çıkarıcı).
"""
import re

from .textnorm import compact

KNOWN_BRANDS = {
    "longines": "Longines", "tissot": "Tissot", "casio": "Casio", "seiko": "Seiko",
    "citizen": "Citizen", "hamilton": "Hamilton", "rado": "Rado", "omega": "Omega",
    "oris": "Oris", "mido": "Mido", "certina": "Certina", "swatch": "Swatch",
    "orient": "Orient", "guess": "Guess", "fossil": "Fossil", "lacoste": "Lacoste",
    "diesel": "Diesel", "police": "Police", "tagheuer": "TAG Heuer", "breitling": "Breitling",
    "rolex": "Rolex", "calvinklein": "Calvin Klein", "tommyhilfiger": "Tommy Hilfiger",
    "michaelkors": "Michael Kors", "emporioarmani": "Emporio Armani",
    "frederiqueconstant": "Frederique Constant", "raymondweil": "Raymond Weil",
    "cartier": "Cartier", "bvlgari": "Bvlgari", "tudor": "Tudor", "hublot": "Hublot",
    "montblanc": "Montblanc", "zenith": "Zenith", "panerai": "Panerai", "belleross": "Bell & Ross",
}
# Alt markalar ana markaya bağlanır.
BRAND_ALIASES = {"gshock": "casio", "edifice": "casio", "babyg": "casio", "protrek": "casio",
                 "sheen": "casio"}

_LONGINES = re.compile(r"\bL\.?\d(?:[.\s-]?\d){7}\b", re.I)
_TISSOT = re.compile(r"\bT\.?\d(?:[.\s-]?\d){12}\b", re.I)
_CASIO = re.compile(r"\b[A-Z]{1,5}-?\d{2,5}[A-Z]*(?:-[0-9A-Z]+)+\b", re.I)
_PATTERNS = {"longines": _LONGINES, "tissot": _TISSOT, "casio": _CASIO}
# `casio-ga-2100rc-1adr-kol-saati-57467` adresinde tireler referansın devamı sanılmasın.
_SLUG_TAIL = re.compile(r"-(kol-saati|erkek|kadin|bayan|unisex|cocuk).*$", re.I)
# Rotap Saat Cartier kodlarının başına `CR` ekliyor: `CRWSTA0108` = `WSTA0108`.
_SKU_PREFIXES = {"cartier": "CR"}
# Mağaza iç kodu gibi duran değerler referans sayılmaz.
_INTERNAL_CODE = re.compile(r"^[A-Z]{1,3}\d{4,}\.\d+$", re.I)

# Başlıktan genel referans çıkarma (biçimi bilinmeyen markalar için son çare)
_REF_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-./][A-Za-z0-9]+)*")
# Ölçü, su geçirmezlik ve malzeme gibi referansa benzeyen ama referans olmayanlar.
_NOT_A_REF = re.compile(r"^(\d+(MM|M|ATM|BAR|CM|L|GR)|\d+MM\d*|316L|304L|\d+ATM\d*|[A-Z]+\d?)$")


def brand_key(text: str) -> str | None:
    """Metinde geçen bilinen markayı döndürür."""
    value = compact(text)
    for key in KNOWN_BRANDS:
        if key in value:
            return key
    for alias, key in BRAND_ALIASES.items():
        if alias in value:
            return key
    return None


def brand_name(key: str | None) -> str:
    return KNOWN_BRANDS.get(key or "", (key or "").title())


def title_reference(title: str | None) -> str | None:
    """İlan başlığındaki en uzun, harf ve rakam karışık kod. `Seiko 5 Sports SRPD51K1 44mm` -> `SRPD51K1`."""
    best = None
    for token in _REF_TOKEN.findall(title or ""):
        value = compact(token.strip("-./")).upper()
        if not 5 <= len(value) <= 22 or not (re.search(r"\d", value) and re.search(r"[A-Z]", value)):
            continue
        if _NOT_A_REF.match(value) or _INTERNAL_CODE.match(token):
            continue
        if best is None or len(value) > len(best):
            best = value
    return best


def extract_reference(brand: str | None, fields: list[str | None]) -> str | None:
    """Alanları sırayla tarar; referansı büyük harfli ve ayraçsız döndürür.

    `fields` sırası: productid, mpn, sku, başlık, slug.
    """
    pattern = _PATTERNS.get(brand or "")
    if pattern:
        for value in fields:
            match = pattern.search(_SLUG_TAIL.sub("", value or ""))
            if match:
                return compact(match.group()).upper()
        return None
    for value in fields[:3]:  # Bilinmeyen biçimli markada önce kod alanlarına güvenilir.
        value = (value or "").split("EAN")[0].strip()
        if value and not _INTERNAL_CODE.match(value) and re.search(r"[A-Za-z]", value) \
                and re.search(r"\d", value) and " " not in value:
            reference = compact(value).upper()
            return reference.removeprefix(_SKU_PREFIXES.get(brand or "", ""))
    if brand and len(fields) > 3:
        return title_reference(fields[3])
    return None


def extract_gtin(values: list[str | None]) -> str | None:
    for value in values:
        match = re.search(r"\b\d{13}\b", value or "")
        if match:
            return match.group()
    return None
