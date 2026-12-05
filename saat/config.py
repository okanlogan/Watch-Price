"""Uygulama ayarları. Her değer ortam değişkeniyle değiştirilebilir.

Üretim varsayılanları sitelere saygılıdır: site başına aynı anda tek istek, iki istek
arasında en az 1 saniye. Stres testleri bu değerleri yalnızca sahte (mock) sunucular
için gevşetir; gerçek sitelerde gevşetilmemelidir.
"""
import os
from dataclasses import dataclass, replace
from pathlib import Path


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# Arşiv OneDrive dışında durur: eşitleme açık bir SQLite dosyasını bozabilir.
# %LOCALAPPDATA% kullanılmaz: Claude masaüstü uygulaması içinden bu yol başka yere yönleniyor.
DATA_DIR = Path(os.environ.get("SAAT_DATA_DIR") or Path.home() / ".saat-karsilastirma")
DB_PATH = DATA_DIR / "saat.db"

HOST = "127.0.0.1"

# Tarayıcı taklidi yapılmaz; siteler kim olduğumuzu görebilir.
USER_AGENT = "SaatKarsilastirma/0.2 (kisisel fiyat karsilastirma uygulamasi)"


@dataclass(frozen=True)
class ScraperSettings:
    """Ağ katmanının tüm ayarları tek yerde. Testler `replace()` ile kopyasını değiştirir."""
    user_agent: str = USER_AGENT
    global_concurrency: int = _env_int("SAAT_GLOBAL_CONCURRENCY", 16)  # Tüm sitelere aynı anda en fazla istek
    per_host_concurrency: int = _env_int("SAAT_PER_HOST_CONCURRENCY", 1)  # Site başına aynı anda istek
    min_delay: float = _env_float("SAAT_MIN_DELAY", 1.0)  # Aynı siteye iki istek arası en az bekleme (sn)
    max_crawl_delay: float = 10.0  # robots.txt bundan uzun bekleme isterse site atlanır
    request_timeout: float = _env_float("SAAT_REQUEST_TIMEOUT", 30.0)  # Ersa Saat bazen bu kadar sürüyor
    retries: int = _env_int("SAAT_RETRIES", 2)  # Geçici hatada (5xx, zaman aşımı) ek deneme sayısı
    backoff_base: float = 0.5  # Üstel bekleme: base * 2^deneme, ±%50 rastgele
    backoff_max: float = 20.0
    retry_after_cap: float = 30.0  # 429'da bundan uzun Retry-After istenirse beklenmez, site bırakılır
    block_cooldown: float = 3600.0  # 401/403/429 sonrası siteye istek atılmayan süre
    circuit_threshold: int = 3  # Üst üste bu kadar başarısız URL'den sonra devre açılır
    circuit_cooldown: float = 60.0
    cache_ttl: float = 3600.0  # Bellek içi sayfa önbelleği
    cache_max_entries: int = 2000
    cache_max_bytes: int = 64 * 1024 * 1024
    max_body_bytes: int = 8 * 1024 * 1024  # Bundan büyük yanıt okunmaz (bellek koruması)
    max_redirects: int = 5
    accept_language: str = "tr-TR,tr;q=0.9"

    def with_(self, **changes) -> "ScraperSettings":
        return replace(self, **changes)


@dataclass(frozen=True)
class SearchSettings:
    site_budget_seconds: float = 60.0  # Yavaş bir site aramanın tamamını bekletmesin
    max_consecutive_failures: int = 2  # Üst üste bu kadar başarısız sayfadan sonra siteden vazgeçilir
    candidates_for_code: int = 2  # Model koduyla aramada site başına okunacak ürün sayfası
    candidates_for_name: int = 5  # Adla aramada site başına okunacak ürün sayfası
    max_cross_references: int = 4  # Adla aramada diğer sitelerde ayrıca aranacak referans sayısı
    nearest_per_site: int = 2  # Model stokta yoksa site başına okunacak en yakın model sayfası
    nearest_models_shown: int = 3
    # Aynı anda yürütülen arama sayısı. Fazlası sırada bekler (durumları "Sırada" görünür).
    # Sınırsız eşzamanlılık olay döngüsünü saniyelerce kilitler ve arayüz donar (Faz 4 ölçümü).
    max_active_searches: int = 16

    def with_(self, **changes) -> "SearchSettings":
        return replace(self, **changes)


CATALOG_TTL_SECONDS = 24 * 3600  # Sitemap kataloğu günde bir yenilenir
PAGE_CACHE_SECONDS = 3600  # Okunan ürün sayfası bir saat yeniden indirilmez (kalıcı önbellek)
# Yeni sitemap mevcut kataloğun bu oranından azını döndürürse bozuk sayılır, eski katalog korunur.
CATALOG_MIN_KEEP_RATIO = 0.5
SITEMAP_CHILD_LIMIT = 100

SCRAPER = ScraperSettings()
SEARCH = SearchSettings()

# Geriye dönük adlar (eski modüller ve testler için)
NEAREST_MODELS_SHOWN = SEARCH.nearest_models_shown
NEAREST_PER_SITE = SEARCH.nearest_per_site
