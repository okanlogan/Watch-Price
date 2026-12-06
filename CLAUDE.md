# CLAUDE.md — saat-karsilastirma-unified

Bu dosya bu projede çalışacak Claude oturumları için kalıcı yönergedir. Kod değiştirmeden önce oku.

## Proje nedir?

Kullanıcının yazdığı saati (ör. `Casio GA-2100`, `Longines L37823987`, `TANK-MUST-DE-CARTIER`) Türk saat
satıcılarının sitelerinde arayan, aynı modeli satıcılar arasında model koduyla eşleştiren, fiyatları
karşılaştıran ve her araştırmayı arşivde tutan Windows masaüstü uygulaması (FastAPI + HTMX + WebView2).

Bu klasör üç eski klasörün birleşimidir. Eski klasörler 2026-12-06'da `../_legacy_backup/` altına taşındı
(değiştirilmeden; birbirlerinin kardeşi olarak). **Onlara dokunma; uygulama onları kullanmaz.** Karşılaştırma
gerekirse yalnızca oku. Çalışma alanının kökünde yalnızca bu klasör, `_legacy_backup/`, `CLAUDE.md` ve
`baslat.bat` (bu klasördeki `baslat.bat`'ı çağırır) bulunur.

| Eski klasör (`../_legacy_backup/` altında) | Ne alındı |
|---|---|
| `saat-karsilastirma` | Uygulamanın tamamı (çalışan asıl sürüm): satıcı kaydı, JSON-LD okuyucu, referans çıkarma, katalog, arama, arşiv, arayüz, masaüstü, araçlar, 42 testin mantığı |
| `Watch Price Checker` | Yarım kalmış prototip. Alınanlar: 429/503'te `Retry-After` ile yeniden deneme, "şüpheli tarama" kuralı (yeni liste eskisinin yarısından azsa eskisi korunur), başlıktan genel referans çıkarıcı, ek fiyat biçimleri (`12 345,00 TL`, `Fiyat: 1.250 TL ...`). Alınmayanlar ve nedeni README'de |
| `Claude Obsidian` | Tasarım bilgi tabanı (wiki). Kurallar ve kararlar buradan; kodla çelişirse wiki'deki kullanıcı kararları önceliklidir. 2026-12-06 denetimi: tüm kullanıcı kararları kodda. Wiki'de "ileride" diye işaretli, yapılmamış işler: %50'den büyük fiyat farkını işaretleme, GTIN ile çapraz doğrulama, marka/fiyat/stok filtreleri |

## Değişmez kurallar (kullanıcı ve wiki kararları)

1. **Sitelere saygı.** robots.txt her istekte denetlenir; site başına varsayılan 1 eşzamanlı istek ve
   istekler arası ≥1 sn; `Crawl-delay` > 10 sn ise site atlanır; `User-Agent` dürüsttür.
2. **Engel aşılmaz.** 401/403 veya ısrarlı 429 → site 1 saat bırakılır, ilanlar fiyatsız ve bağlantıyla
   gösterilir. Proxy, tarayıcı taklidi, TLS taklidi (`curl_cffi` vb.), CAPTCHA çözme **eklenmez**.
3. **Sitelerin arama sayfaları kullanılmaz** (robots.txt yasaklıyor). Arama, sitemap'lerden kurulan yerel
   katalogda yapılır; yalnızca ürün sayfaları canlı okunur.
4. **Dürüst gösterim.** Stokta olmayan teklif en düşük fiyat sayılmaz; resmi olmayan satıcı
   "Resmi satıcı doğrulanmadı" etiketiyle gösterilir; en düşük resmi değilse resmi fiyat ayrıca yazılır.
5. **Arşiv yalnızca kullanıcı silerse silinir.** Veritabanı `%USERPROFILE%\.saat-karsilastirma\saat.db`
   (OneDrive dışı; `%LOCALAPPDATA%` Claude uygulaması içinden yönlendirildiği için kullanılmaz).
   Bu dosya eski uygulamayla ortaktır; şema değişiklikleri **yalnızca ekleyici** olmalı.
6. **Fiyat kuruş olarak tamsayı saklanır.** `0` = fiyat okunamadı (yalnız bağlantı).
7. Stres/kaos testleri **asla gerçek sitelere istek atmaz**; yalnızca `tests/mockshop.py` sunucuları.
   `MOCK_SCRAPER=true` bunu zorlar: `transport.guard_live()` yerel olmayan her adresi (yönlendirme adımları
   dahil) `LiveNetworkDisabled` ile reddeder. CI'da her zaman açıktır.

## Mimari (katmanlar)

```
saat/
  config.py            Tüm ayarlar (ScraperSettings, SearchSettings); ortam değişkeniyle değiştirilebilir
  core/                SAF: ağ yok, veritabanı yok. Girdi metin/dict, çıktı veri sınıfı
    textnorm.py          Türkçe katlama, compact, fiyat → kuruş
    references.py        Marka tanıma, model kodu çıkarma (Longines/Tissot/Casio biçimleri + genel)
    productpage.py       HTML → ProductPage (JSON-LD → bozuk JSON-LD → microdata → OpenGraph)
    query.py             Kullanıcı sorgusu çözümleme, yazım düzeltme, kod yakınlığı
    compare.py           Teklifleri modele gruplama, en düşük/resmi fiyat, fark yüzdesi
    sites.py             Satıcı kaydı ve marka bazlı resmi satıcı kanıtları
    fuzzy.py             RapidFuzz varsa o, yoksa difflib
  scraper/             YALNIZ AĞ: veritabanı ve ayrıştırma bilmez
    client.py            AsyncScraper (aşağıdaki "İstek hattı")
    transport.py         HttpxTransport (üretim) / StdlibTransport (bağımlılıksız) / FakeTransport (test)
    robots.py            RFC 9309 robots.txt (joker, `$`, en uzun eşleşme) — Protego bağımlılığı kaldırıldı
    cache.py             TTL + LRU + bayt sınırlı bellek önbelleği
    sitemap.py           Sitemap dizinlerini izleyip ürün adreslerini toplar
    errors.py            FetchError > Blocked / RobotsDenied / TransportError / ResponseTooLarge
  storage/             YALNIZ VERİTABANI: ağ bilmez
    db.py                Şema, ekleyici yükseltme, bütünlük raporu, arşiv yazma/okuma, toplu teklif yazma
    catalog_repo.py      Katalog yazma (FTS5 trigram diziniyle), yerel arama, öneriler, paket (bundle)
  service/             ORKESTRASYON: scraper + core + storage'ı birleştirir
    search.py            run_search, SearchGate (aynı anda yürütülen arama sınırı)
    catalog_sync.py      Katalog yenileme + şüpheli sitemap kuralı
    archive.py           Ekran için okuma modeli (arşiv listesi, araştırma ayrıntısı)
    similar.py           Elle derlenmiş stil grupları
  web/                 ARAYÜZ: FastAPI rotaları + Jinja şablonları + statik dosyalar
    app.py, render.py, templates/, static/
  desktop.py           WebView2 penceresi, boş port, tek kopya
  data/katalog.json.gz Uygulamayla gelen 104 bin adreslik satıcı kataloğu
```

Bağımlılık yönü tek yönlüdür: `web → service → (scraper, storage) → core`. `core` hiçbir şeyi içe
aktarmaz (yalnız `config`). `scraper` veritabanını, `storage` ağı bilmez. Bunu bozma.

## Veri akışı

1. `/ara` → `core.query.parse_query` → `db.get_or_create_search` → `db.start_run` → arka plan görevi.
2. `service.search.run_search` (önce `SearchGate`'te sıra bekler):
   - Site başına `_first_pass`: katalog yoksa `catalog_sync.ensure_fresh`; `catalog_repo.find_urls`
     (trigram dizini) → kodla aramada 2, adla aramada 5 aday adres.
   - `_scan_urls`: kalıcı sayfa önbelleği (`page_cache`, 1 saat) → yoksa `AsyncScraper.get_text` →
     `core.productpage.parse_product` → ilgili mi? → teklif. Site bitince teklifler ve sayfa önbelleği
     **tek işlemde** yazılır.
   - Adla aramada bulunan en sık 4 referans diğer sitelerde de aranır (`_cross_pass`).
   - Aranan model stokta yoksa aynı markanın en yakın kodları (`_nearest_pass`).
   - Hangi yoldan biterse bitsin `finish_run` (done / error / interrupted). "running" kalmaz.
3. `/arastirma/{id}` → `service.archive.search_detail` → `core.compare.group_offers` → şablon.

## İstek hattı (scraper/client.py)

Bellek önbelleği → tek uçuş (aynı adrese eşzamanlı istekler tek ağ isteği) → site engelli mi / devre açık
mı → robots.txt (site başına bir kez, tek uçuş) → site semaforu (`per_host_concurrency`) → hız sınırı
(zaman dilimi önceden ayrılır; bekleme genel kotayı TUTMAZ; uyandıktan sonra son *gerçek* gönderimden
bu yana `delay` geçtiği ayrıca denetlenir — Windows zamanlayıcı sapması aralığı kısaltmasın) → bekledikten sonra engel yeniden denetlenir →
genel semafor (`global_concurrency`, yalnız ağ çağrısı boyunca) → `asyncio.wait_for(timeout)` →
sınıflandırma:

| Yanıt | Davranış |
|---|---|
| 200 | Dön; 429 sonrası yavaşlamış site hızını yavaşça geri kazanır |
| 401 / 403 | Site `block_cooldown` (1 sa) engelli → `Blocked` |
| 429 | Site hızı yarıya iner (AIMD). `Retry-After` ≤ 30 sn ve deneme hakkı varsa bekle/yeniden dene; yoksa engelle |
| 5xx, zaman aşımı, bağlantı kopması | Üstel bekleme + ±%50 jitter (`Retry-After` varsa o), siteye giden tüm istekler ötelenir |
| Gövde > 8 MB | `ResponseTooLarge`, yeniden denenmez |
| Diğer 4xx | `FetchError`, yeniden denenmez |
| Üst üste 3 URL başarısız | Devre `circuit_cooldown` boyunca açık |

## Komutlar

```bat
:: Uygulama (kaynaktan)
baslat.bat
:: Paket (.exe)
paketle.bat
:: Tüm testler + kaos + stres
testleri_calistir.bat
```

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-test.txt   # test ortamı (Linux: .venv/bin)
python -m unittest discover -s tests -t . -v          # 78 birim/entegrasyon testi (FastAPI yoksa rota testleri atlanır)
python -m stress.chaos_test --out reports/chaos.json  # 20 kaos senaryosu
python -m stress.stress_test --refs 240 --retailers 12 --real-catalog --no-tracemalloc --soak 8 --out reports/stress_final.json
python -m stress.stress_test --profile                # cProfile çıktısıyla (süreler 4-5 kat şişer)
python -m stress.profile_hotspots --out reports/hotspots.json   # Gerçek katalogla mikro ölçümler
python tools/satici_denetle.py www.ornek.com          # Yeni satıcı adayını sına (gerçek siteye istek atar!)
```

Testler yalnızca standart kütüphane `unittest` gerektirir (pytest de çalıştırabilir). `psutil` varsa bellek
ölçülür. FastAPI yoksa rota testleri atlanır; şablonlar yine Jinja ile işlenip sınanır.

## Sürekli entegrasyon (`.github/workflows/ci.yml`)

- `main`'e her push ve `main`'e açılan her PR'da çalışır; aynı dal/PR'ın eski çalıştırması iptal edilir.
- Matris: windows-latest/py3.14 (asıl hedef), ubuntu-latest/py3.14, ubuntu-latest/py3.11 (en eski; sabitlenmiş
  `python-multipart`/`fastapi` sürümleri ≥3.11 istiyor).
- `MOCK_SCRAPER=true`, `SAAT_DATA_DIR` geçici klasör; bağımlılıklar `requirements-test.txt` (masaüstü ve
  paketleme paketleri yok).
- Sıra ve süre sınırları: birim (5 dk) → kaos (5 dk) → stres 240×12, gerçek katalog, soak 3 (8 dk); iş 20 dk.
  Rapor JSON'ları artefakt olarak yüklenir.
- Yerel ortam değişkenleri: `.env.example` (uygulama .env yüklemez; gizli anahtar gerekmez).

## Değişiklik yaparken

- Yeni satıcı: `tools/satici_denetle.py` "uygun" demeli → `saat/core/sites.py`'ye `Site` kaydı. Marka kanıtı
  yalnızca markanın/distribütörün kendi kaynağından.
- `catalog_url` tablosuna **yalnızca `catalog_repo`** yazar (`replace_urls`, `add_urls`). Doğrudan yazılan
  satır trigram dizinine girmez (uygulama açılışında sayı farkı görülürse dizin yeniden kurulur).
- Trigram dizinine `ESCAPE` içeren LIKE gönderme: dizin devre dışı kalır, tablo taranır (Faz 4'te ölçüldü).
- Arka plan aramaları **tek paylaşılan bağlantı** kullanır. `with conn:` bloğunun içine `await` koyma;
  koyarsan başka bir aramanın işlemi yarıda commit edilebilir.
- Şema değişikliği: `SCHEMA`'ya `IF NOT EXISTS` ile ekle, sütun eklemeyi `init()` içinde `_columns` ile yap,
  sütuna bağlı dizini sütun eklendikten sonra oluştur (bu hata Faz 2'de testle yakalandı).
- Performans iddiası yazmadan önce `stress/` araçlarıyla ölç; `--profile` ve tracemalloc süreleri şişirir.
- Değişiklikten sonra: birim testleri + `stress.chaos_test` + kısa `stress.stress_test` geçmeli.
