"""Ürün sayfasından fiyat ve kimlik bilgisini okur. Saf fonksiyon: HTML girer, `ProductPage` çıkar.

Okuma sırası:
1. JSON-LD (`@type: Product`). Ersa Saat'in bloğu geçerli JSON değildir (`"image"` alanına
   şablon kodu sızmış); çözülemezse alanlar tek tek düzenli ifadeyle okunur.
2. JSON-LD yoksa veya fiyatsızsa schema.org microdata (`itemprop="price"`) ve OpenGraph
   (`product:price:amount`) etiketleri. Site şablonunu değiştirip JSON-LD'yi kaldırırsa
   fiyat yine okunur.
Fiyat TL değilse, sıfır/negatifse veya hiç yoksa sayfa atlanır (`None`).
"""
import html as html_lib
import json
import re
from dataclasses import dataclass

from .references import brand_key, extract_gtin, extract_reference
from .textnorm import parse_price_kurus, slug_of

_BLOCK = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
_PRODUCT_TYPE = re.compile(r'"@type"\s*:\s*"Product"')
_META = re.compile(r"<(?:meta|link)\s+[^>]*>", re.I)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')', re.I)
_ITEMPROP_TEXT = re.compile(
    r'<(?:span|div|p|strong|b)[^>]*itemprop\s*=\s*["\'](price|priceCurrency|name|sku|mpn|availability)["\'][^>]*>([^<]{1,200})<',
    re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_MAX_SCAN = 2_000_000  # Çok büyük sayfaların yalnızca başı taranır (düzenli ifade maliyeti sınırlı kalsın)


@dataclass
class ProductPage:
    url: str
    title: str
    brand: str | None
    reference: str | None
    gtin: str | None
    price_kurus: int
    availability: str  # in_stock | out_of_stock | unknown


def _is_product(node: dict) -> bool:
    kind = node.get("@type")
    return kind == "Product" or (isinstance(kind, list) and "Product" in kind)


def _find_product(data) -> dict | None:
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            if _is_product(node):
                return node
            if isinstance(node.get("@graph"), list):
                stack.extend(node["@graph"])
    return None


def _from_regex(block: str) -> dict | None:
    if not _PRODUCT_TYPE.search(block):
        return None

    def field(name: str) -> str | None:
        match = re.search(rf'"{name}"\s*:\s*"?([^",}}\n]+)', block)
        return match.group(1).strip() if match else None

    brand = re.search(r'"brand"\s*:\s*\{[^}]*"name"\s*:\s*"([^"]+)"', block)
    return {
        "name": field("name"), "sku": field("sku"), "mpn": field("mpn"),
        "productid": field("productid"), "gtin13": field("gtin13"),
        "brand": brand.group(1) if brand else None,
        "offers": {"price": field("price"), "priceCurrency": field("priceCurrency"),
                   "availability": field("availability")},
    }


def _from_markup(text: str) -> dict | None:
    """Microdata ve OpenGraph etiketleri. JSON-LD kaldırılmış şablonlar için."""
    values: dict[str, str] = {}
    for tag in _META.findall(text):
        attrs = {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4))
                 for m in _ATTR.finditer(tag)}
        key = attrs.get("itemprop") or attrs.get("property") or attrs.get("name")
        content = attrs.get("content", attrs.get("href"))
        if key and content is not None:
            values.setdefault(key.lower(), html_lib.unescape(content).strip())
    for name, value in _ITEMPROP_TEXT.findall(text):
        values.setdefault(name.lower(), html_lib.unescape(value).strip())
    price = values.get("price") or values.get("product:price:amount") or values.get("og:price:amount")
    currency = (values.get("pricecurrency") or values.get("product:price:currency")
                or values.get("og:price:currency"))
    if not price or not currency:
        return None
    title = values.get("name") or values.get("og:title")
    if not title:
        match = _TITLE.search(text)
        title = html_lib.unescape(match.group(1)).strip() if match else None
    return {
        "name": title, "sku": values.get("sku"), "mpn": values.get("mpn"), "productid": None,
        "gtin13": values.get("gtin13"), "brand": values.get("brand") or values.get("product:brand"),
        "offers": {"price": price, "priceCurrency": currency,
                   "availability": values.get("availability") or values.get("product:availability")},
    }


def _first_offer(product: dict) -> dict:
    offers = product.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    return offers if isinstance(offers, dict) else {}


def _availability(value) -> str:
    text = str(value or "").lower().replace(" ", "")
    if "instock" in text:
        return "in_stock"
    if any(word in text for word in ("outofstock", "soldout", "discontinued", "oos")):
        return "out_of_stock"
    return "unknown"


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return _text(value.get("name"))
    if isinstance(value, list):
        return _text(value[0]) if value else None
    return str(value).strip() or None


def _price_of(product: dict) -> tuple[int | None, str]:
    offer = _first_offer(product)
    currency = str(offer.get("priceCurrency") or "").upper()
    price = parse_price_kurus(offer.get("price") or offer.get("lowPrice"))
    return price, currency


def parse_product(html: str, url: str) -> ProductPage | None:
    """Sayfada TL fiyatlı bir ürün yoksa `None` döndürür. Hiçbir girdide istisna fırlatmaz."""
    if not html:
        return None
    text = html[:_MAX_SCAN]
    product, price, currency = None, None, ""
    for block in _BLOCK.findall(text):
        try:
            candidate = _find_product(json.loads(block))
        except (ValueError, RecursionError):
            candidate = _from_regex(block)
        if candidate:
            candidate_price, candidate_currency = _price_of(candidate)
            if product is None or candidate_price is not None:
                product, price, currency = candidate, candidate_price, candidate_currency
            if candidate_price is not None:
                break
    if price is None:
        markup = _from_markup(text)
        if markup:
            product = markup
            price, currency = _price_of(markup)
    if not product or currency != "TRY" or price is None:
        return None

    title = _text(product.get("name")) or slug_of(url).replace("-", " ")
    sku, mpn = _text(product.get("sku")), _text(product.get("mpn"))
    productid = _text(product.get("productid"))
    gtin_field = _text(product.get("gtin13")) or _text(product.get("gtin"))
    slug = slug_of(url)
    # Ersa'nın JSON-LD markası `G-SHOCK ICONIC` olabilir; önce başlık ve slug denenir.
    brand = brand_key(title) or brand_key(slug) or brand_key(_text(product.get("brand")) or "")
    return ProductPage(
        url=url, title=title[:300], brand=brand or (_text(product.get("brand")) or "").lower() or None,
        reference=extract_reference(brand, [productid, mpn, sku, title, slug]),
        gtin=extract_gtin([gtin_field, sku, mpn]),
        price_kurus=price, availability=_availability(_first_offer(product).get("availability")),
    )
