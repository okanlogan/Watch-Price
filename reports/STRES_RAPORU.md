# Stres, Kaos ve Darboğaz Raporu

Tarih: 2026-12-05. Tüm testler sahte perakendeci sunucularıyla yapıldı; gerçek sitelere **hiç istek atılmadı**.
Ham veriler bu klasördeki JSON dosyalarındadır. İki ortamda çalıştırıldı:

- **Bulut:** Python 3.13, SQLite 3.53, 2 çekirdek (geliştirme ve önce/sonra ölçümleri)
- **Bu bilgisayar (Linux VM):** Python 3.10.12, SQLite 3.37.2, 4 çekirdek (`*_cihaz_py310.json`)

> Not: cProfile ve tracemalloc süreleri 4-5 kat şişiriyor. Önce/sonra karşılaştırmaları hep aynı ölçüm
> ayarıyla yapıldı; "son durum" sayıları ölçüm araçları kapalıyken alındı.

## 1. Testler

| Paket | Sonuç (bulut) | Sonuç (bu bilgisayar, Py 3.10) |
|---|---|---|
| Birim + entegrasyon (`unittest`) | 71 test geçti, 4 atlandı | 71 test geçti, 4 atlandı |
| Kaos senaryoları | 20 / 20 | 20 / 20 |
| Stres testi doğrulama ölçütleri | 10 / 10 | 10 / 10 |

Atlanan 4 test FastAPI HTTP rotalarıdır (bu ortamlarda FastAPI kurulu değil). Şablonlar FastAPI'siz ayrıca
işlenip sınandı. Windows sanal ortamında hepsi çalışır.

## 2. Yüksek yük ve eşzamanlılık

**Kurulum:** 240 saat referansı (Longines, Tissot, Casio, Seiko) × 12 perakendeci, 1.701 gerçek teklif.
240 aramanın hepsi **aynı anda** gönderilir. Perakendeciler ayrı bir süreçte, her biri ayrı portta.
Veritabanında ayrıca gerçek 104.388 adreslik katalog var (sorgular gerçek boyutta tabloda çalışır).

### Son durum (bu bilgisayar, `stress_cihaz_py310.json`)

| Tur | Süre | Verim | Arama gecikmesi p50 / p95 / p99 | Döngü gecikmesi p99 | RSS zirve | Ağ isteği |
|---|---|---|---|---|---|---|
| 1. Soğuk | 2,07 sn | 116 arama/sn | 1,12 / 2,02 / 2,04 sn | 47 ms | 52,9 MB | 1.701 |
| 2. Sıcak (önbellek) | 1,35 sn | 178 arama/sn | 0,70 / 1,31 / 1,32 sn | 68 ms | 52,9 MB | **0** |
| 3. Fiyatları yenile | 2,04 sn | 118 arama/sn | 1,11 / 1,99 / 2,01 sn | 44 ms | 53,7 MB | 1.701 |

- Doğruluk (her turda): model bulundu **%100**, satıcı sayısı doğru **%100**, en düşük fiyat doğru **%100**,
  veritabanına yazılan yanlış fiyat **0**, çökme **0**.
- Tek istek gecikmesi: p50 36 ms, p95 56 ms, p99 75 ms.
- Sınırlar tutuldu: sitede aynı anda en fazla 4 istek (ayar 4), genel en fazla 32 (ayar 32).
- Veritabanı: `integrity_check = ok`, yabancı anahtar hatası 0, yetim teklif 0, "running" kalan tarama 0.
- **Sızıntı denetimi:** 4 ek önbelleksiz tur (960 arama, ~6.800 istek): RSS 54,4 → 56,3 MB. Buluttaki 8 turluk
  denetimde 59,5 → 60,7 MB, son iki turda düz. Kalan küçük artış SQLite sayfa önbelleği (8 MB ile sınırlı)
  ve büyüyen veritabanından geliyor, sızıntı değil. Python yığını tur sonunda 4,3 MB.

Üretim ayarlarıyla (site başına 1 istek, istekler arası 1 sn) aynı yük site başına ~142 istek demek; yani
yaklaşık 2,5 dakika sürer. Bu bilinçli bir yavaşlıktır, sitelere saygı kuralının sonucu.

## 3. Kaos ve hata dayanıklılığı

Her senaryoda 6 perakendeci var: 2'si temiz (kontrol), 4'üne hata enjekte edildi; 40 arama aynı anda.
**Her senaryoda** şunlar denetlendi: çökme yok, veritabanı bütün, yanlış fiyat yazılmadı, kontrol satıcıları %100.

| Senaryo | Kaos satıcılarında doğru fiyat | Davranış |
|---|---|---|
| Eksik fiyat etiketi (%50) | %44-78 | Fiyatsız sayfa atlandı |
| Şablon değişti → microdata | **%100** | Yedek okuyucu buldu |
| Şablon değişti → OpenGraph | **%100** | Yedek okuyucu buldu |
| Şablon tamamen değişti (yapısal veri yok) | %0 | Çökmedi, uydurma fiyat yok |
| Bozuk JSON-LD (Ersa tipi) | **%100** | Alan alan kurtarıldı |
| Yarım kesilmiş JSON-LD (%50) | %48-54 | Atlandı |
| 429, kısa Retry-After (%30) | %52-100 | Beklendi, yeniden denendi; ısrar edince site bırakıldı (proje kuralı) |
| 429, Retry-After 3600 sn | site bırakıldı | Engelden sonra site başına en fazla 1 istek (yoldaki); kalan 83 ilan bağlantıyla |
| 503 fırtınası (%40) | %84-96 | Üstel bekleme ile 57 yeniden deneme |
| Zaman aşımı (%30, 2 sn askı) | %92-100 | 0,4 sn'de kesildi, yeniden denendi |
| Bağlantı kopması (%30) | %92-100 | Yeniden denendi |
| 9 MB gövde (%20) | %81-91 | Okunmadı, yeniden denenmedi (bellek korundu) |
| USD ve negatif fiyat | %43-58 | Hiçbiri fiyat olarak yazılmadı |
| 8 üründen sonra kalıcı 403 | site bırakıldı | Engelden sonra en fazla 1 istek; kalan 68 ilan bağlantıyla |
| robots.txt 500 | %0 | **Hiç ürün isteği atılmadı** |
| robots.txt ürünleri yasaklıyor | %0 | **Hiç ürün isteği atılmadı** |
| Sitemap 503 | %0 | "Ürün listesi alınamadı", diğer siteler etkilenmedi |
| Karma fırtına | %52-92 | Hepsi bir arada |
| Toplu iptal (40 arama sürerken) | - | 36 tarama "interrupted", "running" kalmadı |
| **Süreç SIGKILL ile öldürüldü** | - | Veritabanı sağlam (`ok`), açılışta yarım taramalar kapatıldı, 1.009 teklif korundu |

## 4. Darboğazlar ve düzeltmeler

### Bulunan ve düzeltilen

| # | Darboğaz | Nasıl bulundu | Düzeltme | Etki |
|---|---|---|---|---|
| 1 | **Arama başına ayrı SQLite bağlantısı:** her biri ~2 MB sayfa önbelleği ayırıyordu | 240 eşzamanlı arama, gerçek katalog: RSS 57 → 214 MB | Arka plan aramaları tek bağlantıyı paylaşıyor (aynı olay döngüsü, işlem içinde `await` yok) | RSS zirvesi **214 → 61 MB** |
| 2 | **Olay döngüsü kilitlenmesi:** 240 arama × 12 site = 2.880 eşzamanlı görev | Döngü gecikmesi ölçümü: p99 1,1-1,4 sn (arayüz donar) | `SearchGate`: aynı anda 16 arama, fazlası sırada (8/16/32/64/sınırsız denendi) | Döngü gecikmesi p99 **1.127 → 31-68 ms**, verim aynı |
| 3 | **Katalog araması tam tablo taraması** (`LIKE '%x%'`, 104 bin satır) | Mikro ölçüm | SQLite FTS5 trigram dizini (+25 MB disk); dizin ve tarama yolu birebir aynı sonucu verir (testli) | 16 sitede sorgu başına 47 → 12 ms; öneri tuş başına 13,3 → 2,3 ms |
| 4 | Trigram dizini `ESCAPE` içeren LIKE'ta devre dışı kalıyor | İlk denemede sorgu **6,6 kat yavaşladı** | Yalnız harf/rakam aramalarında `ESCAPE` kaldırıldı | Yukarıdaki kazanç bu düzeltmeyle geldi |
| 5 | En yakın model: markanın tüm adresleri Python'da puanlanıyordu | Mikro ölçüm: 489 ms | Önce kod ailesi (`code[:n]`) dizinle süzülüyor; matematiksel olarak eşdeğer | **20 kat** (489 → 24 ms) |
| 6 | Arşiv sayfası N+1 sorgu | 400 aramalı arşiv: 567 ms | Toplu sorgular | **6,7 kat** (567 → 85 ms) |
| 7 | Sayfa başına ayrı commit (sayfa önbelleği) | cProfile: 28 bin `__exit__` | Site bitince teklif + önbellek tek işlemde | Commit sayısı site başına 1 (diğer düzeltmelerle birlikte sıcak turda CPU −%31) |
| 8 | Türkçe katlama her karakterde Unicode ayrıştırması | cProfile: 989 bin üreteç çağrısı | ASCII hızlı yolu + sınırlı `lru_cache` | 3,4 kat |
| 9 | Engelli sitede robots.txt her istekte yeniden indiriliyordu (eski koddaki hata) | Birim testi | Engel süresi robots hatasında da uygulanıyor | Engelli siteye 1 istek |
| 10 | Hız sınırında bekleyen istek, site o arada engellense de gönderiliyordu | Kaos testi (403/429 sonrası istek sayımı) | Beklemeden sonra engel yeniden denetleniyor | Engelden sonra istek ≤ yoldaki istek sayısı |
| 11 | 429 alan siteye aynı hızla devam | Kaos testi | AIMD: 429'da site hızı yarıya iner, başarılı yanıtla geri gelir | Bilinçli yavaşlama: kısa Retry-After senaryosu 0,6 → 3,2 sn. İlk denemede hız hiç geri gelmiyordu (42 sn); düzeltildi |
| 12 | Eski arşivde yeni dizin, sütun eklenmeden kuruluyordu (çökme) | Yükseltme testi | Dizin, sütun eklendikten sonra | Eski arşivler açılıyor |
| 13 | Site başına istek aralığı `min_delay`'in altına düşebiliyordu: dilimler önceden ayrıldığından, geç uyanan bir isteğin ardındaki istek erken gidiyordu (Windows zamanlayıcı sapması ~15 ms) | `test_per_host_pacing_spaces_requests` aralıklı başarısız (42 ms < 45 ms) | Uyanınca son *gerçek* gönderimden bu yana `delay` geçtiği de denetlenir (`_Host.last_sent`) | Sitelere saygı kuralı (≥ min_delay) artık zamanlayıcı sapmasında da tutuyor; 5/5 tekrar geçti |
| 14 | Arka plan araması `run_search` kendi `finish_run`'ına ulaşmadan patlarsa tarama sonsuza dek "running" kalıyordu | Eskimiş rota testi (`gate` parametresi) bu yolu tetikledi | `_run_in_background` son savunma hattı: hata olursa tarama `error` ile kapatılır (yeni test) | "running kalmaz" kuralı her yoldan korunuyor |
| 15 | Kaos/stres betikleri Windows konsolunda (cp1252) `İ` yazarken çöküyordu | `python -m stress.chaos_test` | stdout/stderr UTF-8'e ayarlanıyor | Betikler her konsolda çalışıyor |
| 16 | Testlerin gerçek siteye gitmesini engelleyen zorunlu bir kilit yoktu | Denetim | `MOCK_SCRAPER=true` → `guard_live()` yerel olmayan adresi (yönlendirmeler dahil) reddeder; CI'da açık (3 yeni test) | CI gerçek satıcılara istek atamaz |
| 17 | Devre kesici ayakta olan siteye açılıyordu: yeniden denemeleri uzun süren başarısız adresler sona yığılınca "üst üste 3 hata" sayılıyor, sıradaki tüm ürünler "yanıt vermiyor" alıyordu | CI (Ubuntu) `503_firtinasi`: r03 kapsama 64 % (< 70); yerelde 8 çalıştırmanın 3'ünde devre açıldı, 68 %'e kadar düştü | Adres denenirken siteden başarılı yanıt geldiyse (`_Host.last_ok`) o hata devre sayacına eklenmez (yeni test) | 15 çalıştırmada devre hiç açılmadı, r03 sabit 84 %; gerçekten çökmüş sitede davranış aynı |
| 18 | `baslat.bat` yarıda kalan ilk kurulumdan sonra bir daha açılmıyordu: sanal ortam klasörü var diye paketler hiç kurulmuyor, `ModuleNotFoundError: No module named 'uvicorn'` ile çöküyor, pencere `pause` olmadığı için hatayı göstermeden kapanıyordu | Paketsiz sanal ortamla `-m saat` çalıştırılarak yeniden üretildi | Yeni başlatıcı: kurulum damgası (`kurulum-tamam.txt` = `requirements.txt` kopyası) yoksa ya da farklıysa kurulum yeniden yapılır; her adımın çıkış kodu denetlenir, hata olursa `pause`; içe aktarma ön denetimi; uygulama `pythonw` ile konsolsuz açılır; Python 3.11+ yoksa (Store kısayolu dahil) anlaşılır mesaj | `uvicorn` silinmiş sanal ortamda başlatıcı eksiği kurdu ve uygulamayı açtı (3 sn); kök başlatıcıdan da açıldı |
| 19 | Çöken arka plan araması `RuntimeError`'ı yeniden fırlattığı için asyncio konsola "Task exception was never retrieved" döküyordu | Test çıktısı | Hata `saatapp.web` günlüğüne yazılıyor, tarama `error` olarak kapanıyor | Konsolda sahipsiz görev hatası yok |
| 20 | Eski sürümdeki 2 test birleşik projeye taşınmamıştı (masaüstü sunucusunun boş portta açılıp kapanması, `/katalog-durumu`) | Eski klasörlerin denetimi | Testler eklendi; `webview` artık yalnız pencere açılırken içe aktarılıyor, böylece sunucu testi CI'da da çalışıyor | 78 test |

### Önce / sonra (aynı ölçüm ayarı)

Gerçek katalogla mikro ölçümler (`hotspots_baseline.json` → `hotspots_after.json`):

| İşlem | Önce | Sonra | Kat |
|---|---|---|---|
| Öneri (20 sorgu) | 265,9 ms | 45,4 ms | 5,9 |
| 16 sitede katalog araması (20 sorgu) | 940,6 ms | 246,0 ms | 3,8 |
| En yakın model (16 site) | 489,3 ms | 24,4 ms | 20,0 |
| Satıcı sayımı | 36,9 ms | 0,44 ms | 83 |
| Arşiv sayfası (400 araştırma) | 567,0 ms | 84,6 ms | 6,7 |
| Ana sayfa (son 6) | 7,9 ms | 1,3 ms | 6,3 |
| 20 bin adres sıkıştırma | 126,6 ms | 37,6 ms | 3,4 |

Stres testi, cProfile + tracemalloc açık, sınırsız eşzamanlılık (`stress_baseline.json` → `stress_after_instrumented.json`):

| Tur | Süre | CPU | Verim | RSS zirve |
|---|---|---|---|---|
| Soğuk | 6,26 → 5,56 sn | 6,12 → 5,41 sn | 38 → 43 /sn | 160 → 57 MB |
| Sıcak | 2,82 → 2,00 sn | 2,71 → 1,88 sn | 85 → 120 /sn | 188 → 60 MB |
| Yenile | 7,18 → 5,98 sn | 6,99 → 5,77 sn | 34 → 40 /sn | 189 → 61 MB |

Gerçek katalogla eski davranış (arama başına bağlantı, sınırsız) ve yeni davranış, ölçüm araçları kapalı
(`real_old_style.json` → `stress_final.json`):

| Ölçü | Eski davranış | Yeni |
|---|---|---|
| RSS zirve | 214 MB | 60 MB |
| Döngü gecikmesi p99 | 984-1.384 ms | 31-39 ms |
| Arama gecikmesi p95 (soğuk) | 2,03 sn | 1,54 sn |

### Kalan darboğazlar (düzeltilmedi, nedenleriyle)

- **Ağ ve hız sınırı:** Üretimde süreyi belirleyen sitelerin yanıt süresi ve bilinçli 1 sn'lik beklemedir.
  Gevşetilmedi (proje kuralı).
- **Ayrıştırma CPU'su:** Sayfa başına ~31 µs; JSON-LD `json.loads` ağırlıklı. Önemli değil.
- **Trigram dizini 3 karakterden kısa aramalarda kullanılamıyor:** `ga` gibi 2 harflik öneri tam taramaya düşer
  (yine de 104 bin satırda birkaç ms).
- **`StdlibTransport` bağlantı havuzu tutmaz:** testlerde ve httpx olmayan ortamda kullanılır. Üretimde
  `HttpxTransport` bağlantı havuzu kullanır, ama bu ortamda httpx olmadığı için çalıştırılamadı.

## 5. Son doğrulama (2026-12-06, Python 3.14.2, Windows 11, `MOCK_SCRAPER=true`)

| Paket | Sonuç |
|---|---|
| Birim + entegrasyon | 78/78 geçti |
| Başlatma duman testi | Kök ve proje `baslat.bat`: pencere açıldı, `/`, `/arsiv`, `/saticilar`, `/katalog-durumu`, `/oneri` → 200; uygulama günlüğünde hata yok |
| Kaos | 20/20 senaryo geçti (`reports/chaos.json`) |
| Stres 240 ref × 12 satıcı, gerçek katalog (104 bin adres), soak 8 | Tüm hükümler geçti (`reports/stress_final.json`) |

Stres turları (240 eşzamanlı arama; bulunma, satıcı sayısı ve en düşük fiyat doğruluğu %100; yanlış fiyat 0):

| Tur | Arama gecikmesi p50 / p95 / p99 (sn) | Duvar (sn) | CPU (sn) |
|---|---|---|---|
| Soğuk | 1,24 / 2,31 / 2,33 | 2,37 | 2,30 |
| Sıcak önbellek | 0,75 / 1,38 / 1,38 | 1,42 | 1,33 |
| Önbelleksiz yenileme | 1,51 / 2,62 / 2,65 | 2,70 | 2,59 |

Ağ çağrısı gecikmesi p50 41 ms, p99 85 ms; 17.034 sahte sunucu isteği; zirve 32 eşzamanlı istek (genel sınır),
site başına ≤ 4 (ayar). Veritabanı bütünlüğü `ok`, yetim teklif 0, "running" kalan tarama 0.
Bellek: RSS başlangıç 49,4 MB; soak turlarında GC sonrası 62,6 → 66,2 MB ve tur başına artış 0,9 → 0,1 MB'a
düşerek düzleşiyor (sızıntı değil, önbelleklerin dolması; sınır 15 MB).

