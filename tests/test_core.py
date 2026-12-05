"""Saf çekirdek: metin, fiyat, referans, ürün sayfası, sorgu ve karşılaştırma."""
import unittest

from saat.core.compare import group_offers
from saat.core.productpage import parse_product
from saat.core.query import parse_query
from saat.core.references import extract_reference, title_reference
from saat.core.sites import BRAND_LISTED, SELF_DECLARED, Site
from saat.core.textnorm import compact, fold, format_price, parse_price_kurus

KONYALI_PAGE = """<html><script type="application/ld+json">{"@context":"https://schema.org","@type":"Product",
"name":"Casio Edifice ECB-2300DC-1ADF Erkek Kol Saati","sku":"ECB-2300DC-1ADF","gtin13":"4549526412103",
"brand":{"@type":"Brand","name":"CASIO"},"offers":{"@type":"Offer","price":23129.25,"priceCurrency":"TRY",
"availability":"https://schema.org/InStock"}}</script></html>"""

# Ersa Saat'in gerçek bloğundaki bozukluk: "image" alanına şablon kodu sızmış, JSON geçersiz.
ERSA_PAGE = """<script type="application/ld+json"> { "@context": "http://schema.org/", "@type": "Product",
"name": "Casio GA-2100RC-1ADR Kol Saati",
"image": "https://cdn.example/GA-2100RC-1ADR.jpg","S").Replace("Ü", "U").Replace(" ", "").ToString().jpg",
"mpn": "SA10002.230063", "sku": "SA10002.230063", "productid": "GA-2100RC-1ADR",
"brand": {"@type": "Thing", "name": "G-SHOCK ICONIC"},
"offers": { "@type": "Offer", "priceCurrency": "TRY", "price": "9936.05", "availability": "InStock" } }</script>"""

KUZEY_PAGE = """<script type="application/ld+json">[{"@type":"BreadcrumbList"},{"@type":"Product",
"name":"Longines Hydroconquest","sku":"L3.782.4.76.9 EAN:7612356206314","mpn":"L3.782.4.76.9 EAN:7612356206314",
"brand":"Longines","offers":{"price":"103400.00","priceCurrency":"try","availability":"OutOfStock"}}]</script>"""

MICRODATA_PAGE = """<html><head><title>Seiko SRPD51K1</title></head><body>
<div itemscope itemtype="https://schema.org/Product"><h1 itemprop="name">Seiko 5 Sports SRPD51K1</h1>
<meta itemprop="price" content="21.995,00"><meta itemprop="priceCurrency" content="TRY">
<link itemprop="availability" href="https://schema.org/InStock"></div></body></html>"""

OG_PAGE = """<html><head><meta property="og:title" content="Tissot PRX T137.407.11.041.00">
<meta property="product:price:amount" content="23450.00"><meta property="product:price:currency" content="TRY">
</head></html>"""


class TextTest(unittest.TestCase):
    def test_turkish_folding(self):
        self.assertEqual(fold("KONYALI"), "konyali")
        self.assertEqual(fold("konyalı"), "konyali")
        self.assertEqual(compact("GA-2100RL-1ADR"), "ga2100rl1adr")

    def test_price_parsing(self):
        cases = {23129.25: 2312925, "103400.00": 10340000, "1.869,50": 186950, "218.200": 21820000,
                 "1.234.567": 123456700, "0": None, None: None, "abc": None,
                 # Watch Price Checker prototipinden gelen biçimler
                 "12.345,67 TL": 1234567, "₺2.499,90": 249990, "12 345,00 TL": 1234500, 4599: 459900,
                 "1.234.567,50 ₺": 123456750, "999,90": 99990, "0,00 TL": None, True: None, -5: None,
                 "-1500.00": None, "Fiyat: 1.250,00 TL (%10 indirim)": 125000, float("nan"): None,
                 "1,2,3": None}
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_price_kurus(value), expected)

    def test_price_format(self):
        self.assertEqual(format_price(21820000), "218.200 ₺")
        self.assertEqual(format_price(186950), "1.869,50 ₺")
        self.assertEqual(format_price(None), "-")


class ReferenceTest(unittest.TestCase):
    def test_reference_extraction(self):
        cases = [
            ("longines", ["L3.782.4.76.9 EAN:7612356206314"], "L37824769"),
            ("longines", ["longines-l37823987-kol-saati"], "L37823987"),
            ("tissot", ["tissot-t8624102901300-t862-410-29-013-00"], "T8624102901300"),
            ("tissot", ["T137.427.11.041.00"], "T1374271104100"),
            ("casio", ["GA-2100RC-1ADR", "SA10002.230063"], "GA2100RC1ADR"),
            ("casio", ["SA10002.230063", "SA10002.230063", "SA10002.230063", "Casio GA-2100RC-1ADR Kol Saati"],
             "GA2100RC1ADR"),
            ("casio", ["casio-gbd2001dr"], None),
            ("casio", ["casio-ga-2100rc-1adr-kol-saati-57467"], "GA2100RC1ADR"),
            ("seiko", [None, "SRPD51K1", "SRPD51K1"], "SRPD51K1"),
            ("seiko", [None, "SA10002.230063", None], None),
            ("cartier", [None, "CRWSTA0108", "CRWSTA0108"], "WSTA0108"),
            # Kod alanı boşsa başlıktan (biçimi bilinmeyen marka)
            ("seiko", [None, "", "", "Seiko 5 Sport Erkek SRPD51K1 44mm 10ATM", "x"], "SRPD51K1"),
        ]
        for brand, fields, expected in cases:
            with self.subTest(brand=brand, fields=fields):
                self.assertEqual(extract_reference(brand, fields), expected)

    def test_title_reference_ignores_sizes_and_materials(self):
        self.assertIsNone(title_reference("Çelik 316L kasa 42MM 10ATM"))
        self.assertEqual(title_reference("Orient Bambino RA-AC0M02S10B"), "RAAC0M02S10B")


class ProductPageTest(unittest.TestCase):
    def test_clean_jsonld(self):
        page = parse_product(KONYALI_PAGE, "https://x.test/casio-ecb-2300dc-1adf-kol-saati-57467")
        self.assertEqual((page.brand, page.reference, page.gtin), ("casio", "ECB2300DC1ADF", "4549526412103"))
        self.assertEqual((page.price_kurus, page.availability), (2312925, "in_stock"))

    def test_broken_jsonld_falls_back_to_fields(self):
        page = parse_product(ERSA_PAGE, "https://x.test/casio-g-shock-ga-2100rc-1adr-kol-saati-d36")
        self.assertEqual((page.brand, page.reference, page.price_kurus), ("casio", "GA2100RC1ADR", 993605))

    def test_list_jsonld_with_ean_in_sku(self):
        page = parse_product(KUZEY_PAGE, "https://x.test/longines-hydroconquest")
        self.assertEqual((page.reference, page.gtin, page.availability), ("L37824769", "7612356206314", "out_of_stock"))

    def test_rejects_pages_without_try_price(self):
        self.assertIsNone(parse_product("<html>kategori</html>", "https://x.test/a"))
        self.assertIsNone(parse_product(KONYALI_PAGE.replace('"TRY"', '"USD"'), "https://x.test/a"))
        self.assertIsNone(parse_product(KONYALI_PAGE.replace("23129.25", '"-23129.25"'), "https://x.test/a"))
        self.assertIsNone(parse_product(KONYALI_PAGE.replace('"price":23129.25,', ""), "https://x.test/a"))
        self.assertIsNone(parse_product("", "https://x.test/a"))

    def test_changed_template_uses_microdata_and_opengraph(self):
        page = parse_product(MICRODATA_PAGE, "https://x.test/seiko-srpd51k1")
        self.assertEqual((page.reference, page.price_kurus, page.availability), ("SRPD51K1", 2199500, "in_stock"))
        og = parse_product(OG_PAGE, "https://x.test/tissot-prx")
        self.assertEqual((og.brand, og.reference, og.price_kurus), ("tissot", "T1374071104100", 2345000))

    def test_garbage_never_raises(self):
        for junk in ('<script type="application/ld+json">{"@type": "Pro</script>',
                     '<script type="application/ld+json">' + "[" * 5000 + "</script>",
                     "<meta itemprop=price content=>", "\x00\xff" * 100, "<script type='application/ld+json'>null</script>"):
            with self.subTest(junk=junk[:30]):
                self.assertIsNone(parse_product(junk, "https://x.test/a"))


class QueryTest(unittest.TestCase):
    def test_brand_typo_is_corrected(self):
        query = parse_query("Casip GA-2100 kol saati")
        self.assertEqual((query.brand, query.words, query.corrected), ("casio", ["ga2100"], "Casio"))
        self.assertEqual(parse_query("G-Shock GA-2100").brand, "casio")
        self.assertEqual(parse_query("casio ga-2100").key, parse_query("GA-2100 CASIO").key)

    def test_hyphenated_names_split_but_codes_kept(self):
        tank = parse_query("TANK-MUST-DE-CARTIER")
        self.assertEqual((tank.brand, tank.words, tank.has_code), ("cartier", ["tank", "must"], False))
        self.assertEqual(parse_query("GA-2100RL-1ADR").words, ["ga2100rl1adr"])
        seiko = parse_query("Seiko Essentials SWR049")
        self.assertEqual(seiko.required, ["swr049"])
        self.assertTrue(seiko.matches("seikoswr049p1erkek"))

    def test_long_names_tolerate_one_missing_word(self):
        query = parse_query("Tank Must Large Cartier")
        self.assertTrue(query.matches("cartiertankmustwsta0108"))
        self.assertFalse(query.matches("cartiertankfrancaise"))

    def test_empty_and_odd_input(self):
        for text in ("", "   ", None, "!!!", "ı" * 500):
            with self.subTest(text=text):
                parse_query(text)  # Çökmemeli


class CompareTest(unittest.TestCase):
    SITES = {s.key: s for s in (
        Site("a", "A", "https://a", (), BRAND_LISTED, ""), Site("b", "B", "https://b", (), SELF_DECLARED, ""))}

    @staticmethod
    def row(site, url, title, ref, price, availability="in_stock", brand="seiko"):
        return {"site": site, "url": url, "title": title, "reference": ref, "brand": brand,
                "price_kurus": price, "availability": availability, "fetched_at": "2026-01-01T00:00:00+00:00"}

    def test_groups_by_reference_and_infers_missing_code(self):
        rows = [self.row("b", "https://b/1", "SEIKO SRPD51K1 Erkek", "SRPD51K1", 2199500),
                self.row("a", "https://a/2", "Seiko 5 Sport Erkek SRPD51K1", None, 2299500)]
        products = group_offers(rows, self.SITES, query_words=["srpd51k1"])
        self.assertEqual(len(products), 1)
        product = products[0]
        self.assertEqual((product.best.site, product.best_official.site, product.seller_count), ("B", "A", 2))
        self.assertAlmostEqual(product.spread_percent, 4.5465, places=3)

    def test_out_of_stock_is_never_the_best_price(self):
        rows = [self.row("a", "https://a/1", "Seiko X SRPD51K1", "SRPD51K1", 100, "out_of_stock"),
                self.row("b", "https://b/1", "Seiko X SRPD51K1", "SRPD51K1", 200)]
        self.assertEqual(group_offers(rows, self.SITES)[0].best_kurus, 200)


if __name__ == "__main__":
    unittest.main()
