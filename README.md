# Saat Karşılaştırma (birleşik sürüm)

[![CI](https://github.com/okanlogan/saat-karsilastirma/actions/workflows/ci.yml/badge.svg)](https://github.com/okanlogan/saat-karsilastirma/actions/workflows/ci.yml)

Yazdığın saati Türk saat satıcılarının sitelerinde arayan, aynı modeli satıcılar arasında model koduyla
eşleştiren, fiyatları karşılaştıran ve her satıcının orijinal sattığına dair kanıtı gösteren Windows
masaüstü uygulaması. Araştırdığın her saat arşivde kalır.

Bu klasör `saat-karsilastirma`, `Watch Price Checker` ve `Claude Obsidian` klasörlerinin birleşimidir.
Eski klasörler değiştirilmeden çalışma alanındaki `_legacy_backup/` klasörüne taşındı. Mimari ve çalışma kuralları için [CLAUDE.md](CLAUDE.md), stres ve kaos
testi sonuçları için [reports/STRES_RAPORU.md](reports/STRES_RAPORU.md).

## Kullanım

- **Kaynaktan çalıştırma:** `baslat.bat`'a çift tıkla (bu klasördeki ya da çalışma alanı kökündeki; kökteki
  bunu çağırır). Python 3.11+ gerekir. İlk açılışta `%USERPROFILE%\.saat-karsilastirma\venv-unified` sanal
  ortamını kurar (OneDrive dışında; eski sürümün ortamına dokunmaz) ve `requirements.txt` paketlerini yükler
  (1-3 dk). Yarıda kalan kurulum bir sonraki açılışta kendiliğinden tamamlanır; `requirements.txt` değişince
  paketler yeniden kurulur. Uygulama konsolsuz kendi penceresinde açılır. Bir adım başarısız olursa konsol
  kapanmaz, hata yazılı kalır. Pencere (WebView2) açılamazsa arayüz varsayılan tarayıcıda açılır.
- **Tek dosyalık uygulama:** `paketle.bat` → `dist\SaatKarsilastirma.exe` (paketleme araçları
  `requirements-build.txt`).
- Arşiv eski sürümle aynı dosyadadır: `%USERPROFILE%\.saat-karsilastirma\saat.db`. Eski araştırmalar
  görünür. Yükseltme yalnızca ekleme yapar (yeni dizinler); eski sürüm aynı dosyayı açmaya devam edebilir.
- Satıcı listeleri uygulamayla gelir (104.388 adres); ilk arama beklemez, listeler arka planda günde bir
  yenilenir.

## Klasör yapısı

```
saat-karsilastirma-unified/
├── CLAUDE.md, README.md
├── baslat.bat, paketle.bat, testleri_calistir.bat, uygulama.py
├── requirements.txt (çalışma), requirements-build.txt (paket), requirements-test.txt (test/CI)
├── saat/
│   ├── config.py        Tüm ayarlar
│   ├── core/            Saf mantık: metin, fiyat, referans, ürün sayfası, sorgu, karşılaştırma, satıcılar
│   ├── scraper/         Yalnız ağ: async istemci, taşıyıcılar, robots.txt, önbellek, sitemap
│   ├── storage/         Yalnız SQLite: şema, arşiv, katalog (FTS5 trigram dizini)
│   ├── service/         Orkestrasyon: arama, katalog yenileme, arşiv okuma modeli, benzer saatler
│   ├── web/             FastAPI rotaları, Jinja şablonları, CSS/HTMX
│   ├── desktop.py       WebView2 penceresi
│   └── data/            Uygulamayla gelen katalog
├── tests/               78 test + sahte perakendeci sunucusu (mockshop.py)
├── stress/              Stres testi, kaos testi, sıcak nokta ölçümü
├── tools/               satici_denetle.py
├── packaging/           İkon, katalog paketleyici
└── reports/             Ölçüm çıktıları (JSON) ve STRES_RAPORU.md
```

## Veri akışı

```
Kullanıcının saati ─► sorgu çözümleme (marka düzeltme, kod/ad ayrımı)
                        │
                        ▼
              yerel katalog (sitemap'ler, FTS5 trigram) ─► site başına 2-5 aday ürün adresi
                        │
                        ▼
   AsyncScraper: önbellek → tek uçuş → robots.txt → site semaforu + hız sınırı → genel semafor
                 → zaman aşımı → yeniden deneme (üstel + jitter) / engel / devre kesici
                        │
                        ▼
   ürün sayfası ayrıştırma (JSON-LD → bozuk JSON-LD → microdata → OpenGraph; yalnız TL)
                        │
                        ▼
   site başına tek işlemde arşive yazma ─► model koduyla gruplama ─► en düşük / resmi fiyat ─► ekran
```

## Testler

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-test.txt   # Linux/macOS: .venv/bin
export MOCK_SCRAPER=true    # PowerShell: $env:MOCK_SCRAPER = "true"
python -m unittest discover -s tests -t . -v
python -m stress.chaos_test --out reports/chaos.json
python -m stress.stress_test --refs 240 --retailers 12 --real-catalog --no-tracemalloc --soak 8
python -m stress.profile_hotspots
```

veya Windows'ta `testleri_calistir.bat`. Stres ve kaos testleri gerçek sitelere **hiç istek atmaz**; her
sahte perakendeci ayrı bir portta gerçek bir HTTP sunucusudur, böylece site başına hız sınırı ve
eşzamanlılık gerçekten sınanır. `MOCK_SCRAPER=true` bunu zorlar: gerçek taşıyıcılar yerel olmayan her
adresi (yönlendirmeler dahil) reddeder.

Her push ve `main`'e açılan her PR'da GitHub Actions (`.github/workflows/ci.yml`) aynı üç paketi Windows
(Python 3.14) ve Ubuntu (Python 3.14 ve 3.11) üzerinde çalıştırır. Kullanılabilir ayarlar: `.env.example`.

## Birleştirmede verilen kararlar

**Alınanlar (Watch Price Checker'dan):** `Retry-After`'a uyan yeniden deneme; "şüpheli tarama" kuralı
(yeni sitemap eskisinin yarısından az adres verirse eski katalog korunur); başlıktan genel model kodu
çıkarıcı (ölçü/su geçirmezlik/malzeme ayıklanır); ek fiyat biçimleri.

**Alınmayanlar:** Zamanlanmış toplu tarama (wiki kararı: arama kullanıcının saatiyle başlar), `requests`
tabanlı senkron istemci, `REAL` fiyat sütunu (kuruş tamsayısı korunur), `%LOCALAPPDATA%` veritabanı yolu
(Claude uygulaması içinden yönlendiriliyor), favori/ilan takibi şeması (arayüzü hiç yazılmamıştı; sunucu
var olmayan bir `static/` klasörüne bakıyordu, adaptör yoktu, giriş noktası yoktu: ölü kod).

**Ölü ve tekrarlanan kod:** İki ayrı HTTP istemcisi, iki `fold()`, iki fiyat ayrıştırıcı, iki referans
çıkarıcı ve iki veritabanı katmanı tek modüle indirildi. Kullanılmayan `config.PORT` ve Protego bağımlılığı
kaldırıldı (robots.txt yorumlayıcı RFC 9309'a göre yazıldı ve testlendi).

## Bilinen sınırlar

- Liste Türkiye'deki her satıcıyı kapsamaz (16 site). Konyalı Saat, ABT Saat, Greenwich ve Akif Saat fiyat
  okumaya izin vermiyor; bu sitelerin ilanları fiyatsız, bağlantıyla görünür.
- Sitemap'ler stoğu biten ürünleri içermeyebilir; en yakın model yalnızca model koduna göre seçilir.
- Fiyat, sitenin sayfa verisinde bildirdiği fiyattır; sepet indirimi veya taksit farkı içermeyebilir.
- Teklifler site bittiğinde topluca yazılır; ekranda sonuçlar sayfa sayfa değil site site belirir.
- FastAPI kurulu değilse HTTP rota testleri atlanır (şablonlar yine Jinja ile sınanır); `requirements-test.txt`
  kurulu ortamda ve CI'da hepsi çalışır. Python ≥ 3.11 gerekir.
