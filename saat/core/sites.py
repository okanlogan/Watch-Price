"""Taranan satıcılar ve orijinallik kanıtları.

Yeni satıcı eklemek için buraya bir kayıt eklemek yeterlidir. Bir satıcı ancak şu
koşullarla eklenir: robots.txt ürün sayfalarına izin veriyor, ürün sitemap'i var ve
ürün sayfasında TL fiyatlı schema.org Product verisi bulunuyor.

Güven düzeyi marka bazındadır: bir satıcının Tissot için resmi listede olması,
Casio için de yetkili olduğunu göstermez.
"""
from dataclasses import dataclass, field

OFFICIAL = "official"  # Markanın Türkiye distribütörü
BRAND_LISTED = "brand_listed"  # Markanın resmi satış noktası listesinde
OTHER_BRAND = "other_brand"  # Başka bir markanın resmi listesinde, bu marka doğrulanmadı
SELF_DECLARED = "self_declared"  # Markadan bağımsız bir kanıt bulunamadı

# Son iki düzey için kesin "resmi değil" yazılmaz: kanıt bulamamak, yetkisiz olduğunu göstermez.
TRUST_LABELS = {
    OFFICIAL: "Resmi distribütör",
    BRAND_LISTED: "Resmi satıcı",
    OTHER_BRAND: "Resmi satıcı doğrulanmadı",
    SELF_DECLARED: "Resmi satıcı doğrulanmadı",
}
TRUST_ORDER = {OFFICIAL: 0, BRAND_LISTED: 1, OTHER_BRAND: 2, SELF_DECLARED: 3}
OFFICIAL_TIERS = {OFFICIAL, BRAND_LISTED}


@dataclass(frozen=True)
class Evidence:
    tier: str
    url: str


@dataclass(frozen=True)
class Site:
    key: str
    name: str
    home: str
    product_sitemaps: tuple[str, ...]
    default_tier: str
    default_note: str
    brands: dict[str, Evidence] = field(default_factory=dict)
    url_must_contain: str | None = None
    url_must_not_contain: tuple[str, ...] = ()

    def trust_for(self, brand: str | None) -> Evidence:
        return self.brands.get(brand or "", Evidence(self.default_tier, ""))


SITES: tuple[Site, ...] = (
    Site(
        key="konyali", name="Konyalı Saat", home="https://www.konyalisaat.com.tr",
        product_sitemaps=("https://www.konyalisaat.com.tr/sitemap-products.xml",),
        default_tier=OTHER_BRAND,
        default_note="Longines ve Tissot'un resmi satış noktası listelerinde yer alıyor. Site fiyat okumaya izin vermiyor.",
        brands={
            "longines": Evidence(BRAND_LISTED, "https://www.longines.com/tr/store/id/konyali-saat-akasya-istanbul-172336"),
            "tissot": Evidence(BRAND_LISTED, "https://www.tissotwatches.com/tr-tr/store/konyal-saat-akasya/a1vNN0000020VacYAE"),
        },
    ),
    Site(
        key="edip", name="Edip Saat", home="https://www.edipsaat.com",
        product_sitemaps=("https://www.edipsaat.com/media/sitemap/edip_products_index.xml",),
        default_tier=OTHER_BRAND,
        default_note="Longines, Hamilton ve Oris'in resmi listelerinde yer alıyor. Tissot'un yeni listesinde bulunamadı.",
        brands={
            "longines": Evidence(BRAND_LISTED, "https://www.longines.com/tr/store/id/edip-saat-aquaflorya-istanbul-1632040"),
            "hamilton": Evidence(BRAND_LISTED, "https://hamiltonwatch.com/en-gb/store-locator/turkiye/no-region/istanbul/edip-saat-aquaflorya"),
            "oris": Evidence(BRAND_LISTED, "https://www.oris.ch/en-SG/storefinder/7122-edip-saat-istanbul-aqua-florya-avm"),
        },
    ),
    Site(
        key="ersa", name="Ersa Saat", home="https://www.ersasaat.com.tr",
        product_sitemaps=(
            "https://www.ersasaat.com.tr/sitemap.xml", "https://www.ersasaat.com.tr/sitemap1.xml",
            "https://www.ersasaat.com.tr/sitemap2.xml", "https://www.ersasaat.com.tr/sitemap3.xml",
        ),
        default_tier=SELF_DECLARED,
        default_note="Casio'nun Türkiye distribütörü olduğunu belirtiyor; diğer markalar doğrulanmadı.",
        brands={"casio": Evidence(OFFICIAL, "https://www.ersasaat.com.tr/shopcasio-guvenilir-mi")},
        url_must_contain="kol-saati", url_must_not_contain=("/blog/",),
    ),
    Site(
        key="rotap", name="Rotap Saat", home="https://www.rotapsaat.com",
        product_sitemaps=("https://www.rotapsaat.com/sitemap.xml",),
        default_tier=OTHER_BRAND,
        default_note="Longines ve Tissot'un resmi satış noktası listelerinde yer alıyor (İzmir, Ankara).",
        brands={
            "longines": Evidence(BRAND_LISTED, "https://www.longines.com/tr/store/id/rotap-saat-izmir-izmir-1505477"),
            "tissot": Evidence(BRAND_LISTED, "https://www.tissotwatches.com/tr-tr/store/rotap-saat/a1vNN0000020VipYAE"),
        },
        url_must_contain="/tr/",
    ),
    Site(
        key="sinan", name="Sinan Saat", home="https://sinansaat.com",
        product_sitemaps=("https://sinansaat.com/sitemap/products/0.xml", "https://sinansaat.com/sitemap/products/1.xml",
                          "https://sinansaat.com/sitemap/products/2.xml"),
        default_tier=OTHER_BRAND,
        default_note="Longines, Tissot, Seiko ve TAG Heuer'in resmi satış noktası listelerinde yer alıyor (Ankara).",
        brands={
            "longines": Evidence(BRAND_LISTED, "https://www.longines.com/tr/store/id/sinan-saat-armada-ankara-172017"),
            "tissot": Evidence(BRAND_LISTED, "https://www.tissotwatches.com/tr-tr/store/sinan-saat-armada/a1vNN0000020MihYAE"),
            "seiko": Evidence(BRAND_LISTED, "https://www.seikowatches.com/tr-tr/stores/id-00063"),
            "tagheuer": Evidence(BRAND_LISTED, "https://www.tagheuer.com/us/en/stores/tr-ankara-sinan-saat---armada-mall-1681281/"),
        },
    ),
    Site(
        key="ugur", name="Uğur Saat", home="https://ugursaat.com.tr",
        product_sitemaps=("https://ugursaat.com.tr/sitemap.xml",),
        default_tier=OTHER_BRAND,
        default_note="Rolex'in satıcı listesinde görünüyor (Ankara). Sayfa elle açılamadı, sitedeki Rolex bölümü bunu destekliyor.",
        brands={"rolex": Evidence(BRAND_LISTED, "https://www.rolex.com/rolex-dealers/ugursaat-307/rswi_3724-ankara-turkey")},
    ),
    Site(
        key="etap", name="Etap Saat", home="https://www.etapsaat.com",
        product_sitemaps=tuple(f"https://www.etapsaat.com/sitemap/products/{n}.xml" for n in range(5)),
        default_tier=OTHER_BRAND,
        default_note="Tissot'un resmi satış noktası listesinde yer alıyor (Ankara, Eskişehir).",
        brands={"tissot": Evidence(BRAND_LISTED, "https://www.tissotwatches.com/tr-tr/store/etap-saat-ankamall/a1vNN0000020bsrYAA")},
    ),
    Site(
        key="gunduz", name="Gündüz Saat", home="https://www.gunduzsaat.com.tr",
        product_sitemaps=("https://www.gunduzsaat.com.tr/SiteMap1.xml", "https://www.gunduzsaat.com.tr/SiteMap2.xml",
                          "https://www.gunduzsaat.com.tr/SiteMap3.xml"),
        default_tier=OTHER_BRAND,
        default_note="Tissot'un resmi satış noktası listesinde yer alıyor (Samsun).",
        brands={"tissot": Evidence(BRAND_LISTED, "https://www.tissotwatches.com/tr-tr/store/g-nd-z-saat/a1vNN0000020XCbYAM")},
    ),
    Site(
        key="abt", name="ABT Saat", home="https://www.abtsaat.com",
        product_sitemaps=("https://www.abtsaat.com/SiteMap1.xml", "https://www.abtsaat.com/SiteMap2.xml",
                          "https://www.abtsaat.com/SiteMap3.xml"),
        default_tier=OTHER_BRAND,
        default_note="Hamilton'un resmi mağaza listesinde yer alıyor (İstanbul). Site fiyat okumaya izin vermiyor.",
        brands={"hamilton": Evidence(BRAND_LISTED, "https://www.hamiltonwatch.com/tr-tr/store-locator/turkiye/istanbul/istanbul/abt-saat")},
    ),
    Site(
        key="greenwich", name="Greenwich", home="https://greenwich.com.tr",
        product_sitemaps=("https://greenwich.com.tr/sitemap.xml",),
        default_tier=OTHER_BRAND,
        default_note="Tissot'un resmi satış noktası listesinde yer alıyor (İstanbul). Site fiyat okumaya izin vermiyor.",
        brands={"tissot": Evidence(BRAND_LISTED, "https://www.tissotwatches.com/tr-tr/store/greenwich-zorlu-center/a1vNN0000020bwBYAQ")},
        url_must_contain="/products/",
    ),
    Site(
        key="akif", name="Akif Saat", home="https://akifsaat.com",
        product_sitemaps=("https://akifsaat.com/sitemap.xml",),
        default_tier=SELF_DECLARED,
        default_note="Tissot'un eski listesinde görünüyordu, yeni listede doğrulanamadı. Site fiyat okumaya izin vermiyor.",
        url_must_contain="/products/",
    ),
    Site(
        key="kuzey", name="Kuzey Saat", home="https://kuzeysaat.com",
        product_sitemaps=("https://kuzeysaat.com/sitemap.xml",),
        default_tier=SELF_DECLARED,
        default_note="Longines ve Tissot aramalarımızda resmi listede bulunamadı.",
        url_must_contain="saat",
    ),
    Site(
        key="marka", name="Marka Saatçilik", home="https://www.markasaatcilik.com",
        product_sitemaps=("https://www.markasaatcilik.com/sitemap/products/0.xml",),
        default_tier=SELF_DECLARED,
        default_note="Orijinal ve distribütör garantili sattığını kendisi belirtiyor; resmi kaynaktan doğrulanmadı.",
    ),
    Site(
        key="saatvesaat", name="Saat ve Saat", home="https://www.saatvesaat.com.tr",
        product_sitemaps=("https://www.saatvesaat.com.tr/media/product_sitemap.xml",),
        default_tier=OTHER_BRAND,
        default_note="Seiko'nun resmi satış noktası listesinde yer alıyor; diğer markalar doğrulanmadı.",
        brands={"seiko": Evidence(BRAND_LISTED, "https://www.seikowatches.com/tr-tr/stores/ID-00055")},
    ),
    Site(
        key="yildiz", name="Yıldız Saat (Trabzon)", home="https://yildizsaat.com.tr",
        product_sitemaps=(),
        default_tier=SELF_DECLARED,
        default_note="Yetkili satıcı olduğunu kendisi belirtiyor. Seiko listesindeki Konyalı Yıldız Saat ile aynı işletme değil.",
        url_must_contain="/urun/",
    ),
    Site(
        key="beymen", name="Beymen", home="https://www.beymen.com",
        product_sitemaps=("https://www.beymen.com/tr/sitemap.xml",),
        default_tier=SELF_DECLARED,
        default_note="Büyük mağaza zinciri; marka listelerinde yetkili satıcı olarak doğrulanmadı.",
        url_must_contain="saat",
    ),
)

SITES_BY_KEY = {site.key: site for site in SITES}


def keep_url(site: Site, url: str) -> bool:
    """Sitemap adresi bu sitenin ürün sayfası mı? (`url_must_contain` / `url_must_not_contain`)"""
    lowered = url.lower()
    if site.url_must_contain and site.url_must_contain not in lowered:
        return False
    return not any(part in lowered for part in site.url_must_not_contain)

# Uygulamanın okuyamadığı siteler. Kullanıcı modeli kendi tarayıcısında buralarda arayabilir;
# uygulama bu sitelere istek atmaz, yalnızca arama bağlantısı verir.
MANUAL_SEARCH_SITES = (
    ("Konyalı Saat", "konyalisaat.com.tr"),
    ("ABT Saat", "abtsaat.com"),
    ("Kosovalı Saat", "kosovalisaat.com"),
    ("Öztürk Saat", "ozturksaat.com"),
    ("Trendyol", "trendyol.com"),
    ("Hepsiburada", "hepsiburada.com"),
)
