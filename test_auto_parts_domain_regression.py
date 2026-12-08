"""Regression checks for inventory rules (no database or paid services)."""
import unittest
from datetime import datetime, timezone, timedelta
from auto_parts_domain import money, validate_valuation, public_visible, sales_report

class InventoryRulesTests(unittest.TestCase):
    def test_money_precision(self):
        self.assertEqual(money("12.34"), 1234)
        for value in ("-1", "NaN", "Infinity", "1000001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                money(value)

    def test_valuation_requires_distinct_https_sources(self):
        sources = [
            {"url": "https://example.lt/part/1", "price": "40", "admin_confirmed": True},
            {"url": "https://example2.lt/part/2", "price": "45", "admin_confirmed": True},
        ]
        self.assertEqual(validate_valuation("42.50", "34.00", sources), (4250, 3400))
        with self.assertRaises(ValueError):
            validate_valuation("30", "35", sources)
        with self.assertRaises(ValueError):
            validate_valuation("40", "34", [sources[0], sources[0]])
        with self.assertRaises(ValueError):
            validate_valuation("42.50", "34.00", [sources[0], {"url": "http://example2.lt/2", "price": "45", "admin_confirmed": True}])

    def test_rrr_locale_variants_identify_the_same_listing(self):
        from auto_parts_domain import comparable_listing_key
        lt = "https://rrr.lt/autodalis/abc123-radio"
        en = "https://rrr.lt/en/used-part/ABC123-radio-cd"
        self.assertEqual(comparable_listing_key(lt), comparable_listing_key(en))
        with self.assertRaises(ValueError):
            comparable_listing_key("https://rrr.lt/en/used-part/")
        with self.assertRaises(ValueError):
            comparable_listing_key("https://rrr.lt/en/used-part/abc123/extra")

    def test_autoplius_catalog_not_a_comparable_listing(self):
        from auto_parts_domain import comparable_listing_key
        first = "https://autoplius.lt/skelbimai/bmw-530-2-0-l-sedanas-2018-benzinas-elektra-32985246.html"
        other = "https://m.autoplius.lt/skelbimai/bmw-530-32985246.html?utm_source=x"
        self.assertEqual(comparable_listing_key(first), comparable_listing_key(other))
        for url in ("https://autoplius.lt/skelbimai/naudoti-automobiliai?qt=bmw-530e",
                    "https://autoplius.lt/skelbimai/naudoti-automobiliai/bmw",
                    "https://autoplius.lt/skelbimai/automobiliai"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                comparable_listing_key(url)

    def test_worldwide_evidence_links_and_canonical_identity(self):
        from auto_parts_domain import comparable_listing_key, safe_source_url
        first='https://www.ebay.com/itm/Sepura-SCC3/297830153143?mkcid=1'
        other='https://www.ebay.co.uk/itm/297830153143?utm_source=x'
        self.assertEqual(comparable_listing_key(first),('ebay','297830153143'))
        self.assertEqual(comparable_listing_key(first),comparable_listing_key(other))
        self.assertEqual(comparable_listing_key('https://shop.de/product.php?id=17&lang=de'),
                         comparable_listing_key('https://www.shop.de/product.php?lang=en&id=17&fbclid=x'))
        self.assertNotEqual(comparable_listing_key('https://shop.de/product.php?id=17'),
                            comparable_listing_key('https://shop.de/product.php?id=18'))
        self.assertEqual(safe_source_url('https://bücher.de/item/1?utm_source=x#photo'),
                         'https://xn--bcher-kva.de/item/1')
        sources=[{'url':'https://example.com/item/1','price':80,'currency':'EUR','admin_confirmed':True},
                 {'url':'https://example.co.uk/item/2','price':120,'currency':'EUR','admin_confirmed':True}]
        self.assertEqual(validate_valuation(100,80,sources),(10000,8000))
        sources[1]['currency']='GBP'
        with self.assertRaisesRegex(ValueError,'eurais'):
            validate_valuation(100,80,sources)

    def test_worldwide_evidence_rejects_private_or_redirect_and_search_urls(self):
        from auto_parts_domain import comparable_listing_key
        for url in ('http://shop.de/item/1','https://shop.de:8443/item/1',
                    'https://name:password@shop.de/item/1','https://127.0.0.1/item/1',
                    'https://[::1]/item/1','https://shop.local/item/1','https://shop.internal/item/1',
                    'https://shop.test/item/1','https://shop.de/','https://shop.de/search/one',
                    'https://shop.de/%73earch/one','https://shop.de/item?url=https://other.com/item',
                    'https://shop.de/it\\em/1','https://shop.de/it%5cem/1',
                    'https://ebay.com/sch/i.html?_nkw=SCC3','https://ebay.de/itm/not-an-id'):
            with self.subTest(url=url),self.assertRaises(ValueError):
                comparable_listing_key(url)

    def test_sold_visibility_one_month(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        item = {"status": "sold", "sold_at": (now - timedelta(days=10)).isoformat()}
        self.assertTrue(public_visible(item, now))
        item["sold_at"] = datetime(2026, 9, 22, tzinfo=timezone.utc).isoformat()
        self.assertFalse(public_visible(item, now))

    def test_report_uses_actual_price(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        items = [{"status": "sold", "sold_at": now.isoformat(),
                  "actual_price_cents": 1234, "quick": 999}]
        report = sales_report(items, "7d", now)
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["revenue_cents"], 1234)


class ListingSearchRegressionTests(unittest.TestCase):
    def test_formatted_single_oem_requires_matching_title_and_suffix(self):
        from auto_parts_server import matching_listing
        cases = [
            ("4G0 941 005 F", "Audi žibintas 4G0941005F", True),
            ("4G0941005F", "Audi žibintas 4G0-941-005-F", True),
            ("4G0941005", "Audi žibintas 4G0 941 005 F", False),
            ("4G0941005F", "Audi žibintas 4G0 941 005 C", False),
            ("03G906016", "03G906016AT modulis", False),
            ("0 281 013 294", "Valdymo blokas 0281013294", True),
            ("0281013294", "Valdymo blokas 0 281 013 294", True),
            ("0281013294", "Valdymo blokas 02810132940", False),
            ("63 21 7 123 456", "BMW žibintas 63217123456", True),
            ("63217123456", "BMW žibintas 63 21 7 123 457", False),
            ("0281013294", "Kita detalė", False),
        ]
        for query, title, expected in cases:
            with self.subTest(query=query,title=title):
                # Even an exact number in the snippet or listing URL is
                # insufficient when the listing title does not match.
                self.assertEqual(matching_listing(query,title,query,
                    "https://rrr.lt/autodalis/0281013294"),expected)

    def test_descriptive_query_with_formatted_oem_labels(self):
        from auto_parts_server import matching_listing
        cases = [
            ("Audi 4G0 941 005 F žibintas", "Audi 4G0941005F žibintas", True),
            ("Audi 4G0941005F žibintas", "Audi 4G0-941-005-F žibintas", True),
            ("Audi 4G0941005 žibintas", "Audi 4G0 941 005 F žibintas", False),
            ("Audi 4G0 941 005 F žibintas", "Audi 4G0941005C žibintas", False),
            ("Audi 4G0941005F žibintas", "Audi žibintas", False),
            ("0 281 013 294 valdymo blokas", "Valdymo blokas 0281013294", True),
            ("0281013294 valdymo blokas", "Valdymo blokas 0 281 013 294", True),
            ("0281013294 valdymo blokas", "Valdymo blokas", False),
            ("BMW 63 21 7 123 456 žibintas", "BMW žibintas 63217123456", True),
            ("BMW 63217123456 žibintas", "BMW žibintas 63 21 7 123 457", False),
        ]
        for query, title, expected in cases:
            with self.subTest(query=query,title=title):
                url = "https://rrr.lt/autodalis/abc123-4g0941005f-0281013294"
                self.assertEqual(matching_listing(query,title,query,url),expected)

    def test_standalone_label_candidates_require_identity_evidence(self):
        from auto_parts_server import matching_listing
        cases = [
            ("1234", "Automobilio detalė 1234 €", False),
            ("2007", "Automobilio detalė 2007", False),
            ("A6", "Audi A6 žibintas", False),
            ("AB12", "Detalė AB123", False),
            ("AB12", "Detalė", False),
            ("AB12", "Detalė AB12", True),
            ("ABC123", "Detalė ABC1234", False),
            ("ABC123", "Detalė ABC123", True),
            ("1234567", "Detalė 1234567", True),
            ("1234567", "Detalė", False),
            ("!!!", "Detalė", False),
            ("ab cd", "Detalė", False),
            ("Audi A6 žibintas", "Audi A6 žibintas", True),
        ]
        for query, title, expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,query,
                    "https://rrr.lt/autodalis/abc123-ab12-1234567"),expected)

    def test_exact_numeric_oem_and_primary_listing(self):
        from auto_parts_server import matching_listing
        cases = [
            ("0281013294 valdymo blokas", "Audi valdymo blokas 0281013294", "", "abc123-0281013294-audi-valdymo-blokas", True),
            ("0281013294 valdymo blokas", "Audi valdymo blokas 02810132940", "0281013294", "abc123-02810132940", False),
            ("0281013294", "Variklio blokas 0281013294", "", "abc123-0281013294", True),
            ("0281013294", "Kita detalė", "Susiję 0281013294", "abc123", False),
            ("03G906016", "03G906016AT modulis", "03G906016", "abc123-03g906016at", False),
            ("Audi 2007 žibintas", "Audi žibintas", "2007", "abc123-audi-zibintas", True),
            ("Audi žibintas", "BMW veidrodėlis", "Audi žibintas", "abc123-bmw-veidrodelis", False),
            ("0281013294 valdymo blokas", "Veidrodis 0281013294", "", "abc123-0281013294-veidrodis", False),
        ]
        for query, title, body, slug, expected in cases:
            with self.subTest(query=query, title=title):
                self.assertEqual(matching_listing(query, title, body, "https://rrr.lt/autodalis/" + slug), expected)

    def test_make_and_identifiers_cannot_come_from_related_snippets(self):
        from auto_parts_server import matching_listing
        cases = [
            ("BMW žibintas", "Audi žibintas", "Susiję BMW žibintai", "abc-audi-zibintas", False),
            ("VW Golf žibintas", "Volkswagen Golf žibintas", "", "abc-volkswagen-golf-zibintas", True),
            ("VW Golf žibintas", "VW Passat žibintas", "VW Golf", "abc-vw-passat-zibintas", False),
            ("Audi A6 žibintas", "BMW A6 žibintas", "Audi A6", "abc-bmw-a6-zibintas", False),
            ("0281013294 03G906016", "Blokas 0281013294 03G906016AT", "03G906016", "abc-0281013294-03g906016at", False),
            ("0281013294 03G906016", "Blokas 0281013294 03G906016", "", "abc-0281013294-03g906016", True),
            ("Mercedes-Benz žibintas", "Mercedes žibintas", "", "abc-mercedes-zibintas", True),
        ]
        for query, title, body, slug, expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,body,"https://rrr.lt/autodalis/"+slug),expected)

    def test_bmw_trim_and_part_family(self):
        from auto_parts_server import matching_listing
        cases = [
            ("BMW 530e zibintas", "BMW 520d zibintas", "BMW 530e", False),
            ("BMW 530e zibintas", "BMW 530e zibintas", "", True),
            ("BMW 530e zibintas", "BMW 530 zibintas", "", False),
            ("BMW 320 radijas", "BMW 320 zibintas", "radijas", False),
            ("BMW 320 radijas", "BMW 320 magnetola", "", True),
            ("Audi A4 valdymo blokas", "Audi A4 variklio blokas", "valdymo blokas", False),
        ]
        for query,title,body,expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,body,"https://rrr.lt/autodalis/abc"),expected)

    def test_search_deduplication_matches_review_validator(self):
        from auto_parts_server import listing_key
        from auto_parts_domain import comparable_listing_key
        urls = [
            "https://rrr.lt/autodalis/abc123-radio?utm_source=x",
            "https://rrr.lt/en/used-part/ABC123-radio-cd",
            "https://www.skelbiu.lt/skelbimai/detale-1234.html",
            "https://example.lt/listing/1?variant=&utm_source=x",
        ]
        for url in urls:
            self.assertEqual(listing_key(url), comparable_listing_key(url))
        self.assertEqual(listing_key(urls[0]),listing_key(urls[1]))
        self.assertIsNone(listing_key("https://rrr.lt/autodalis/"))
        self.assertEqual(listing_key("https://example.com/item/1"),('example.com','/item/1',()))

    def test_model_generation_and_accents(self):
        from auto_parts_server import matching_listing
        cases = [
            ("Audi A6 C7 žibintas", "Audi A6 S6 C7 4G Priekinis žibintas", "", "adu7159-4g0941005f-audi-a6-s6-c7-4g-priekinis-zibintas", True),
            ("Audi A6 C7 žibintas", "Audi A4 B8 žibintas", "Audi A6 C7", "abc123-audi-a4-b8-zibintas", False),
            ("BMW X5 E70 žibintas", "BMW X6 E71 žibintas", "BMW X5 E70", "abc123-bmw-x6-e71-zibintas", False),
            ("BMW X5 E70 žibintas", "BMW X5 E70 zibintas", "", "abc123-bmw-x5-e70-zibintas", True),
            ("Audi A6 C7 žibintas", "Audi A60 C70 zibintas", "", "abc123-audi-a60-c70-zibintas", False),
            ("Audi A6 C7 4G0941005F žibintas", "Audi A6 S6 C7 4G Priekinis žibintas 4G0941005F", "", "adu7159-4g0941005f-audi-a6-s6-c7-4g-priekinis-zibintas", True),
            ("Audi A6 C7 4G0941005C žibintas", "Audi A6 S6 C7 4G Priekinis žibintas 4G0941005F", "", "adu7159-4g0941005f-audi-a6-s6-c7-4g-priekinis-zibintas", False),
            ("VW Golf MK5 žibintas", "VW Golf MK6 žibintas", "Golf MK5", "abc123-vw-golf-mk6-zibintas", False),
        ]
        for query, title, body, slug, expected in cases:
            with self.subTest(query=query, title=title):
                self.assertEqual(matching_listing(query, title, body, "https://rrr.lt/autodalis/" + slug), expected)

    def test_numeric_and_roman_named_generations(self):
        from auto_parts_server import matching_listing
        cases = [
            ("VW Golf 5 žibintas", "VW Golf 6 žibintas", "Golf 5", False),
            ("VW Golf 5 žibintas", "Volkswagen Golf V žibintas", "", True),
            ("VW Golf MK5 žibintas", "VW Golf 5 žibintas", "", True),
            ("VW Golf VII", "VW Golf 7", "", True),
            ("VW Golf 5 žibintas", "VW Golf žibintas", "Golf V", False),
            ("VW Golf 5 žibintas", "VW Golf 5 Golf 6 žibintas", "", False),
            ("Ford Focus II generatorius", "Ford Focus Mk2 generatorius", "", True),
            ("Ford Focus 2 generatorius", "Ford Focus 3 generatorius", "", False),
            ("Škoda Octavia III žibintas", "Skoda Octavia 3 žibintas", "", True),
            ("VW Golf 2.0 TDI", "VW Golf 2.0 TDI", "", True),
            ("VW Golf 2015 žibintas", "VW Golf 2015 žibintas", "", True),
            ("VW Golf 5 1K0941005C žibintas", "VW Golf V 1K0941005F žibintas", "", False),
        ]
        for query,title,body,expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,body,
                    "https://rrr.lt/autodalis/abc123-vw-golf-5-zibintas"),expected)

    def test_explicit_mirror_and_lamp_equipment(self):
        from auto_parts_server import matching_listing
        cases = [
            ("BMW 530e veidrodėlio stiklas", "BMW 530e veidrodėlis", "stiklas", False),
            ("BMW 530e veidrodėlis", "BMW 530e veidrodėlio stiklas", "", False),
            ("BMW 530e veidrodėlio stiklas", "BMW 530e veidrodėlio stikliukas", "", True),
            ("BMW 530e veidrodėlio stiklas", "BMW 530e veidrodėlio dangtelis", "", False),
            ("BMW 530e šildomas veidrodėlio stiklas", "BMW 530e veidrodėlio stiklas", "šildomas", False),
            ("BMW 530e šildomas veidrodėlio stiklas", "BMW 530e šildomas veidrodėlio stiklas", "", True),
            ("BMW 530e veidrodėlio stiklas su aklosios zonos indikacija", "BMW 530e veidrodėlio stiklas", "aklosios zonos", False),
            ("BMW 530e veidrodėlio stiklas su aklosios zonos indikacija", "BMW 530e veidrodėlio stiklas su aklosios zonos indikacija", "", True),
            ("Audi A6 C7 LED žibintas", "Audi A6 C7 halogeninis žibintas", "LED", False),
            ("Audi A6 C7 LED žibintas", "Audi A6 C7 LED žibintas", "", True),
            ("Audi A6 C7 LED žibintas", "Audi A6 C7 LED xenon žibintas", "", False),
            ("Audi A6 C7 žibintas", "Audi A6 C7 žibinto valdymo blokas", "", False),
            ("Audi A6 C7 xenon žibintas", "Audi A6 C7 ksenoninis žibintas", "", True),
            ("Audi A6 C7 žibinto lemputė", "Audi A6 C7 žibinto lemputė", "", True),
        ]
        for query,title,body,expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,body,
                    "https://rrr.lt/autodalis/abc123-led-sildomas-stiklas"),expected)


    def test_negated_or_broken_equipment_requires_manual_review(self):
        from auto_parts_server import matching_listing
        mirror = "BMW 530e veidrodėlio stiklas"
        lamp = "Audi A6 C7 žibintas"
        cases = [
            (mirror+" šildomas", mirror+" be šildymo", False),
            (mirror+" šildomas", mirror+" nešildomas", False),
            (mirror+" heated", mirror+" not heated", False),
            (mirror+" heated", mirror+" non-heated", False),
            (mirror+" heated", mirror+" unheated", False),
            (mirror+" šildomas", mirror+" šildymas neveikia", False),
            (mirror+" su aklosios zonos indikacija", mirror+" be aklosios zonos indikacijos", False),
            (mirror+" blind spot", mirror+" without blind spot", False),
            (mirror+" su aklosios zonos indikacija", mirror+" aklosios zonos nėra", False),
            (mirror+" be šildymo", mirror+" šildomas", False),
            (mirror+" be šildymo", mirror+" be šildymo", False),
            (lamp+" LED", lamp+" be LED", False),
            (lamp+" LED", lamp+" without LED", False),
            (lamp+" LED", lamp+" LED neveikia", False),
            (lamp+" xenon", lamp+" no xenon", False),
            (lamp+" LED", lamp+" LED not working", False),
            (lamp+" LED", lamp+" LED be defektų", True),
            (mirror+" šildomas", mirror+" šildomas be defektų", True),
        ]
        for query,title,expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,"",
                    "https://rrr.lt/autodalis/abc123-led-sildomas-stiklas"),expected)

    def test_oem_and_descriptive_queries_exclude_damaged_or_sold_items(self):
        from auto_parts_server import matching_listing
        cases = [
            ("4G0941005F", "Audi žibintas 4G0941005F su defektu", False),
            ("4G0 941 005 F", "Audi žibintas 4G0941005F parduotas", False),
            ("4G0941005F", "Audi LED žibintas 4G0941005F be LED", False),
            ("0281013294", "Valdymo blokas 0281013294 neveikiantis", False),
            ("AB12", "Detalė AB12 sold out", False),
            ("AB12", "Detalė AB12 cracked", False),
            ("BMW 530e veidrodėlis", "BMW 530e veidrodėlis įtrūkęs", False),
            ("Audi A6 žibintas", "Audi A6 žibintas su defektais", False),
            ("Audi A6 žibintas", "Audi A6 žibintas sugedęs", False),
            ("Audi A6 žibintas su defektu", "Audi A6 žibintas", False),
            ("4G0941005F", "Audi žibintas 4G0941005F be defektų", True),
            ("AB12", "Detalė AB12", True),
            ("Audi A6 žibintas", "Audi A6 žibintas", True),
        ]
        for query,title,expected in cases:
            with self.subTest(query=query,title=title):
                self.assertEqual(matching_listing(query,title,"Susijusi prekė parduota",
                    "https://rrr.lt/autodalis/abc123"),expected)


class PriceSnippetRegressionTests(unittest.TestCase):
    def test_only_unambiguous_amounts(self):
        from auto_parts_server import snippet_prices
        cases = [
            ("Detalė 40 €", {40}), ("1 200 EUR", {1200}),
            ("1.200,50 €", {1200.5}), ("nuo 20 €", set()),
            ("iki 20 €", set()), ("10–20 €", set()),
            ("10 € – 20 €", set()), ("€ 10–20", set()),
            ("Pristatymas: 5 €", set()), ("Siuntimo kaina 4 EUR", set()),
            ("Detalė 80 €, pristatymas 5 €", {80}),
            ("40 € 50 €", {40,50}), ("€ 15,50", {15.5}),
            ("BMW 2020, 40 €", {40}),
            ("-40 €", set()), ("−€40", set()), ("Detalė - 40 €", {40}),
            ("50 € (0,83 €/m²)", {50}), ("20 EUR/kg", set()),
            ("Paslaugos mokestis: 5 €", set()), ("service fee € 5", set()),
            ("40 € + 5 € pristatymas", {40}), ("40 € + 5 € service fee", {40}),
            ("26,85 € | RRR", {26.85}), ("59.00 €", {59}),
        ]
        for snippet, expected in cases:
            with self.subTest(snippet=snippet):
                self.assertEqual(snippet_prices(snippet), expected)


    def test_finance_and_net_prices(self):
        from auto_parts_server import snippet_prices
        cases = [
            ("7 500 \u20ac 95 \u20ac / 96 m\u0117n.", {7500}),
            ("6 000 \u20ac 4 958 \u20ac be PVM", {6000}),
            ("M\u0117nesio \u012fmoka: 89 \u20ac", set()),
            ("Pradin\u0117 \u012fmoka 900 EUR", set()),
            ("Bendra mok\u0117tina suma \u2013 4 500 \u20ac", set()),
        ]
        for snippet, expected in cases:
            with self.subTest(snippet=snippet):
                self.assertEqual(snippet_prices(snippet), expected)


class DuplicateSearchSnippetTests(unittest.TestCase):
    def test_reconcile_duplicate_snippets(self):
        from auto_parts_server import accumulate_listing, summarize_listings
        cases = [
            ([("Detalė",""),("Detalė","40 €")],None,False),
            ([("Detalė","40 €"),("Detalė","50 €")],None,True),
            ([("Detalė","40 €"),("Detalė","40 EUR")],None,False),
            ([("Detalė 40 €",""),("Detalė","40 EUR")],40,False),
            ([("Detalė","40 EUR"),("Detalė 40 €","")],40,False),
            ([("Detalė 40 €",""),("Detalė","50 €")],None,True),
            ([("Detalė","50 €"),("Detalė 40 €","")],None,True),
            ([("Detalė","Susijusi prekė 90 €")],None,False),
            ([("Detalė","Pristatymas: 5 €")],None,False),
            ([("Detalė",""),("Detalė","")],None,False),
            ([("Detalė 40 €","Susijusi 90 €")],40,False),
            ([("Detalė","40 € 50 €")],None,True),
        ]
        for snippets, expected, conflict in cases:
            with self.subTest(snippets=snippets):
                groups = {}
                for title, body in snippets:
                    accumulate_listing(groups,("rrr.lt","abc"),"https://rrr.lt/autodalis/abc",title,body)
                prices, candidates = summarize_listings(groups)
                if expected is None:
                    self.assertFalse(prices)
                    self.assertEqual(len(candidates),1)
                    self.assertEqual(candidates[0]["conflicting_prices"],conflict)
                else:
                    self.assertFalse(candidates)
                    self.assertEqual(len(prices),1)
                    self.assertEqual(prices[0]["price"],expected)
                    self.assertFalse(prices[0]["verified"])


class BodyOnlyPriceTests(unittest.TestCase):
    def test_private_search_revocation_stops_queued_provider_calls(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        from auto_parts_server import price_results
        allowed = [True]
        def first_request(*args, **kwargs):
            allowed[0] = False
            return [{"href":"https://shop.lt/used/audi-a6-radio",
                     "title":"Audi A6 radijas 75 EUR","body":""}]
        with patch("auto_parts_server.ThreadPoolExecutor",
                   side_effect=lambda **_: ThreadPoolExecutor(max_workers=1)), \
             patch("auto_parts_server.DDGS") as client:
            client.return_value.text.side_effect=first_request
            status,result=price_results("Audi A6 radijas",permission=lambda: allowed[0])
            self.assertEqual(status,409)
            self.assertEqual(result["prices"],[])
            self.assertEqual(result["candidates"],[])
            client.assert_called_once()
            client.return_value.text.assert_called_once()

    def test_private_search_revocation_during_client_setup_prevents_dispatch(self):
        from unittest.mock import Mock, patch
        from auto_parts_server import price_results
        allowed=[True]
        client=Mock()
        def setup(*args, **kwargs):
            allowed[0]=False
            return client
        with patch("auto_parts_server.DDGS",side_effect=setup):
            status,result=price_results("Audi A6 radijas",permission=lambda: allowed[0])
        self.assertEqual(status,409)
        self.assertEqual(result["prices"],[])
        client.text.assert_not_called()

    def test_local_search_preserves_currency_and_requires_matching_identity(self):
        from unittest.mock import patch
        from auto_parts_server import price_results
        hits=[
            {'href':'https://shop.lt/used/audi-a6-radio','title':'Audi A6 radio 75 EUR','body':''},
            {'href':'https://foreign.de/used/audi-a6-radio','title':'Audi A6 radio 1 EUR','body':''},
            {'href':'https://shop.com/used/audi-a6-radio','title':'Audi A6 radio $85 USD','body':''},
            {'href':'https://shop.co.uk/used/audi-a6-radio','title':'Audi A6 radio £70 GBP','body':''},
            {'href':'https://other.lt/used/audi-a6-radio','title':'Audi A6 radio £70 GBP','body':''},
            {'href':'https://shop.com/used/bmw-a6-radio','title':'BMW A6 radio 40 EUR','body':'Audi A6'},
            {'href':'https://127.0.0.1/audi-a6-radio','title':'Audi A6 radio 1 EUR','body':''},
        ]
        with patch('auto_parts_server.DDGS') as client:
            client.return_value.text.return_value=hits
            status,result=price_results('Audi A6 radijas')
            requests=client.return_value.text.call_args_list
        self.assertEqual(status,200)
        self.assertEqual([(x['price'],x['currency']) for x in result['prices']],[(75,'EUR')])
        self.assertEqual({x['url'] for x in result['candidates']},
                         {'https://other.lt/used/audi-a6-radio'})
        self.assertTrue(all(x['price'] is None for x in result['candidates']))
        self.assertTrue(all(x['verified'] is False for x in result['prices']+result['candidates']))
        self.assertEqual(len(requests),3)
        self.assertTrue(all(call.kwargs['region']=='lt-lt' and 'site:.lt' in call.args[0] for call in requests))
        self.assertTrue(any('audi a6 radio' in call.args[0] for call in requests))

    def test_foreign_locale_duplicates_are_excluded_from_local_search(self):
        from unittest.mock import patch
        from auto_parts_server import price_results
        with patch('auto_parts_server.DDGS') as client:
            client.return_value.text.return_value=[
                {'href':'https://www.ebay.com/itm/297830153143','title':'Sepura SCC3 control head 110 EUR'},
                {'href':'https://www.ebay.de/itm/Sepura-SCC3/297830153143','title':'Sepura SCC3 control head 110 EUR'},
                {'href':'https://www.ebay.com/sch/i.html?_nkw=SCC3','title':'Sepura SCC3 control head 5 EUR'},
            ]
            status,result=price_results('Sepura SCC3 valdymo pultas')
        self.assertEqual(status,200)
        self.assertEqual(result['prices'],[])
        self.assertEqual(result['candidates'],[])

    def test_related_body_price_is_never_prefilled(self):
        from unittest.mock import patch
        from auto_parts_server import price_results
        with patch("auto_parts_server.DDGS") as client:
            client.return_value.text.return_value = [{
                "href": "https://rrr.lt/autodalis/abc123-radio",
                "title": "Audi A6 radijas",
                "body": "Susijusi prekė: generatorius 90 €"}]
            status, result = price_results("Audi A6 radijas")
        self.assertEqual(status, 200)
        self.assertEqual(result["prices"], [])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertIsNone(result["candidates"][0]["price"])
        self.assertFalse(result["candidates"][0]["verified"])


class ContradictoryListingStatusTests(unittest.TestCase):
    def test_sold_or_damaged_duplicate_vetoes_stale_price(self):
        from unittest.mock import patch
        from auto_parts_server import price_results
        good = {"href": "https://rrr.lt/autodalis/abc123-radio",
                "title": "Audi A6 radijas 40 €",
                "body": "Susijusi prekė parduota"}
        other = {"href": "https://rrr.lt/autodalis/def456-radio",
                 "title": "Audi A6 radijas 50 €", "body": ""}
        for condition in ("parduota", "su defektu", "sold", "not available", "nebeturime"):
            bad = {"href": "https://rrr.lt/en/used-part/ABC123-radio-cd",
                   "title": "Audi A6 radijas " + condition, "body": ""}
            for hits in ([good,bad,other], [bad,good,other]):
                with self.subTest(condition=condition, hits=hits):
                    with patch("auto_parts_server.DDGS") as client:
                        client.return_value.text.return_value = hits
                        status, result = price_results("Audi A6 radijas")
                    self.assertEqual(status, 200)
                    self.assertEqual([x["price"] for x in result["prices"]], [50])
                    self.assertEqual(result["candidates"], [])
                    self.assertFalse(result["prices"][0]["verified"])

    def test_related_sold_text_does_not_veto_listing(self):
        from unittest.mock import patch
        from auto_parts_server import price_results
        with patch("auto_parts_server.DDGS") as client:
            client.return_value.text.return_value = [{
                "href": "https://rrr.lt/autodalis/abc123-radio",
                "title": "Audi A6 radijas 40 €",
                "body": "Susijusi prekė parduota"}]
            status, result = price_results("Audi A6 radijas")
        self.assertEqual(status, 200)
        self.assertEqual([x["price"] for x in result["prices"]], [40])
        self.assertFalse(result["prices"][0]["verified"])


if __name__ == "__main__":
    unittest.main()
