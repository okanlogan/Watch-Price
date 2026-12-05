"""Aynı saati satıcılar arasında gruplar ve fiyatları karşılaştırır. Saf fonksiyonlar.

Girdi, veritabanından okunmuş teklif satırlarıdır (dict benzeri); çıktı ekranın
kullandığı `ProductView` listesidir. Veritabanı ve ağ burada yoktur.
"""
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from .references import brand_name
from .sites import OFFICIAL_TIERS, TRUST_LABELS, TRUST_ORDER, Site
from .textnorm import compact, slug_of

NO_PRICE = 0  # offer.price_kurus: fiyat okunamadı, yalnızca bağlantı var
MIN_INFERRED_REFERENCE = 6  # Kısa referanslar başlıkta rastlantıyla geçebilir.
MIN_SHOWN_SPREAD_PERCENT = 0.1


@dataclass
class OfferView:
    site: str
    site_key: str
    url: str
    title: str
    price_kurus: int | None
    availability: str
    tier: str
    tier_label: str
    note: str
    evidence_url: str
    fetched_at: str
    previous_kurus: int | None = None

    @property
    def change_kurus(self) -> int | None:
        if self.price_kurus is None or self.previous_kurus in (None, self.price_kurus):
            return None
        return self.price_kurus - self.previous_kurus

    @property
    def is_purchasable(self) -> bool:
        return self.price_kurus is not None and self.availability != "out_of_stock"

    @property
    def is_official(self) -> bool:
        return self.tier in OFFICIAL_TIERS


@dataclass
class ProductView:
    key: str
    title: str
    brand: str
    reference: str | None
    offers: list[OfferView] = field(default_factory=list)

    @property
    def _purchasable(self) -> list[OfferView]:
        return [offer for offer in self.offers if offer.is_purchasable]

    @property
    def best(self) -> OfferView | None:
        return min(self._purchasable, key=lambda o: (o.price_kurus, TRUST_ORDER[o.tier]), default=None)

    @property
    def best_official(self) -> OfferView | None:
        official = [offer for offer in self._purchasable if offer.is_official]
        return min(official, key=lambda o: (o.price_kurus, TRUST_ORDER[o.tier]), default=None)

    @property
    def best_kurus(self) -> int | None:
        best = self.best
        return best.price_kurus if best else None

    @property
    def same_price(self) -> bool:
        purchasable = self._purchasable
        return len(purchasable) > 1 and len({offer.price_kurus for offer in purchasable}) == 1

    @property
    def spread_percent(self) -> float | None:
        prices = [offer.price_kurus for offer in self._purchasable]
        if len(set(prices)) < 2:
            return None
        spread = (max(prices) - min(prices)) / min(prices) * 100
        return spread if spread >= MIN_SHOWN_SPREAD_PERCENT else None  # 173.099,99 ve 173.100 aynı sayılır

    @property
    def seller_count(self) -> int:
        return len({offer.site_key for offer in self.offers})


def effective_reference(row: Mapping, known: dict[str, str]) -> str | None:
    """Kod alanı boş ilan, başlığında veya adresinde başka ilanın referansı geçiyorsa ona bağlanır."""
    if row["reference"]:
        return row["reference"]
    haystack = compact(f"{row['title']} {slug_of(row['url'])}")
    matches = [ref for key, ref in known.items() if len(key) >= MIN_INFERRED_REFERENCE and key in haystack]
    return max(matches, key=len, default=None)


def _title_rank(title: str, price_kurus: int, query_words: list[str]):
    """Aranan adı içeren, tamamı büyük harf olmayan (`CASIO ... KOL SAATİ`) ve kısa başlık öne geçer."""
    text = compact(title)
    return (price_kurus == NO_PRICE, -sum(word in text for word in query_words), title.isupper(), len(title))


def _offer_sort_key(offer: OfferView):
    return (offer.price_kurus is None, offer.availability == "out_of_stock",
            offer.price_kurus or 0, TRUST_ORDER[offer.tier])


def group_offers(rows: Iterable[Mapping], sites_by_key: Mapping[str, Site],
                 previous: Mapping[str, int] | None = None,
                 query_words: list[str] | None = None) -> list[ProductView]:
    """Teklif satırlarını `marka|referans` anahtarıyla ürünlere toplar ve sıralar."""
    rows = list(rows)
    previous = previous or {}
    query_words = query_words or []
    known = {compact(row["reference"]): row["reference"] for row in rows if row["reference"]}
    products: dict[str, ProductView] = {}
    title_ranks: dict[str, tuple] = {}
    for row in rows:
        site = sites_by_key.get(row["site"])
        if site is None:
            continue
        evidence = site.trust_for(row["brand"])
        offer = OfferView(
            site=site.name, site_key=site.key, url=row["url"], title=row["title"],
            price_kurus=None if row["price_kurus"] == NO_PRICE else row["price_kurus"],
            availability=row["availability"], tier=evidence.tier, tier_label=TRUST_LABELS[evidence.tier],
            note=site.default_note, evidence_url=evidence.url, fetched_at=row["fetched_at"],
            previous_kurus=previous.get(row["url"]))
        reference = effective_reference(row, known)
        key = f"{row['brand'] or ''}|{reference}" if reference else row["url"]
        product = products.get(key)
        rank = _title_rank(row["title"], row["price_kurus"], query_words)
        if product is None:
            product = products[key] = ProductView(
                key=key, title=row["title"], brand=brand_name(row["brand"]), reference=reference)
            title_ranks[key] = _title_rank(row["title"], 1, query_words)
        elif rank < title_ranks[key]:
            product.title = row["title"]
            title_ranks[key] = _title_rank(row["title"], 1, query_words)
        product.offers.append(offer)

    for product in products.values():
        product.offers.sort(key=_offer_sort_key)
    exact = "".join(query_words)

    def order(product: ProductView):
        reference = compact(product.reference or "")
        return (not (exact and exact in reference), product.best is None, -product.seller_count,
                product.best_kurus or 10**15)

    return sorted(products.values(), key=order)
