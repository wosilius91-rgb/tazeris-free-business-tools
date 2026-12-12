"""Original-page pricing, model matching and zero-spend network boundary tests."""

import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import html
import json
import socket
import time
import unittest
from unittest.mock import patch

import auto_parts_market as market


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
IDENTITY = {
    "name": "CB radijo stotelė President Teddy II",
    "search_query": "President Teddy II CB radijo stotelė",
    "visible_codes": [], "kind": "part", "confidence": "high",
    "condition": "used_unknown", "uncertainties": ["Veikimas nepatikrintas"],
}
URL1 = "https://www.skelbiu.lt/skelbimai/president-teddy-ii-cb-radio-12345678.html"
URL2 = "https://www.varle.lt/radijo-rysio-iranga/president-teddy-ii--87654321.html"
URL3 = "https://www.lemona.lt/president-teddy-ii-cb-radio.html"


def product(price="80.00", *, title="President Teddy II CB radijo stotelė", condition="UsedCondition", **offer_changes):
    offer = {"@type": "Offer", "price": price, "priceCurrency": "EUR",
             "availability": "https://schema.org/InStock", "itemCondition": "https://schema.org/" + condition}
    offer.update(offer_changes)
    return {"@context": "https://schema.org", "@type": "Product", "name": title,
            "description": "Parduodama radijo ryšio stotelė.", "offers": offer}


def page(data=None, *, title=None, extra="", canonical=None):
    data = product() if data is None else data
    title = title if title is not None else (data.get("name", IDENTITY["name"]) if isinstance(data, dict) else IDENTITY["name"])
    link = '<link rel="canonical" href="' + html.escape(canonical, quote=True) + '">' if canonical else ""
    return '<html><head>' + link + '</head><body><h1>' + html.escape(title) + '</h1><script type="application/ld+json">' + json.dumps(data) + '</script>' + extra + '</body></html>'


def ecb_xml(date=None, rates=None):
    date = date or datetime.now(timezone.utc).date().isoformat()
    rates = rates or {"USD": "1.25", "GBP": "0.84"}
    return '<Envelope xmlns="http://www.gesmes.org/xml/2002-08-01" xmlns:fx="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><fx:Cube><fx:Cube time="' + date + '">' + ''.join('<fx:Cube currency="' + currency + '" rate="' + str(rate) + '"/>' for currency, rate in rates.items()) + '</fx:Cube></fx:Cube></Envelope>'


class OriginalOfferTests(unittest.TestCase):
    def parse(self, data=None, *, identity=None, **options):
        return market.parse_product_page(URL1, page(data, **options), identity or IDENTITY, now=NOW)

    def test_exact_vw_stereo_model_accepts_radio_wording_not_accessories(self):
        identity = dict(name="VW RCD 310 magnetola", visible_codes=["RCD 310"],
                        kind="part", confidence="high", condition="used")
        result = self.parse(product("50", title="VW radija RCD - 310"), identity=identity)
        self.assertEqual(result["price"], 50)
        self.assertTrue(result["verified"])
        for title in ("VW radija RCD 510", "VW RCD 310 magnetolos rėmelis",
                      "RCD 310 VW", "VW radija RCD 310 AUX adapteris"):
            with self.subTest(title=title):
                self.assertIsNone(self.parse(product("15", title=title), identity=identity))

    def test_own_offer_not_shipping_installments_or_related_product(self):
        data = product("89.50")
        data["offers"]["shippingDetails"] = {"shippingRate": {"value": "4.99", "currency": "EUR"}}
        data["isRelatedTo"] = product("5.00", title="Mikrofonas President Teddy II CB radijo stotelei")
        result = self.parse(data, extra="<p>Pristatymas 4,99 €. Mėnesio įmoka 8,95 €. Panaši prekė 5 €.</p>")
        self.assertEqual(result["price"], 89.5)
        self.assertEqual(result["evidence"], "jsonld_offer")
        self.assertEqual(result["condition"], "used")
        self.assertTrue(result["verified"])
        self.assertNotIn("admin_confirmed", result)
        self.assertEqual(result["observed_at"], NOW.isoformat())

    def test_structured_duplicate_keys_never_override_price_or_availability(self):
        for original, duplicate in (
                ('"price": "80.00"', '"price": "15.00", "price": "80.00"'),
                ('"availability": "https://schema.org/InStock"',
                 '"availability": "https://schema.org/SoldOut", "availability": "https://schema.org/InStock"'),
                ('"priceCurrency": "EUR"', '"priceCurrency": "USD", "priceCurrency": "EUR"')):
            with self.subTest(duplicate=duplicate):
                document = page().replace(original, duplicate)
                self.assertNotEqual(document, page())
                self.assertIsNone(market.parse_product_page(URL1, document, IDENTITY, now=NOW))
        # OpenGraph must not rescue a page whose structured offer has duplicate keys.
        meta = '<meta property="og:type" content="product"><meta property="product:price:amount" content="80"><meta property="product:price:currency" content="EUR"><meta property="product:availability" content="in stock">'
        document = page(extra=meta).replace('"price": "80.00"', '"price": "15.00", "price": "80.00"')
        self.assertIsNone(market.parse_product_page(URL1, document, IDENTITY, now=NOW))

    def test_malformed_structured_evidence_cannot_be_overridden_by_metadata(self):
        meta = '<h1>President Teddy II CB radijo stotelė</h1><meta property="og:type" content="product"><meta property="product:price:amount" content="80"><meta property="product:price:currency" content="EUR"><meta property="product:availability" content="in stock">'
        self.assertIsNotNone(market.parse_product_page(URL1, meta, IDENTITY, now=NOW))
        for broken in (
                '<script type="application/ld+json">{"@type":"Product","offers":</script>',
                '<script type="application/ld+json">{"@type":"Product"',
                '<script type="application/ld+json">' + " " + "x" * 512001 + '</script>',
                '<script type=" application/ld+json ; charset=utf-8">invalid</script>'):
            with self.subTest(prefix=broken[:100]):
                self.assertIsNone(market.parse_product_page(URL1, meta + broken, IDENTITY, now=NOW))
                self.assertIsNone(market.parse_product_page(URL1, page(extra=broken), IDENTITY, now=NOW))
        unrelated = '<script type="application/ld+json">{"@type":"Organization","name":"Example"}</script>'
        self.assertIsNotNone(market.parse_product_page(URL1, meta + unrelated, IDENTITY, now=NOW))

    def test_conflicting_html_attributes_are_not_verified_evidence(self):
        meta = '<h1>President Teddy II CB radijo stotelė</h1><meta property="og:type" content="product"><meta property="product:price:amount" content="80"><meta property="product:price:currency" content="EUR"><meta property="product:availability" content="in stock">'
        self.assertIsNotNone(market.parse_product_page(URL1, meta, IDENTITY, now=NOW))
        for old, new in (
                ('content="80"', 'content="15" content="80"'),
                ('content="in stock"', 'content="sold out" content="in stock"'),
                ('property="product:availability"', 'property="product:condition" property="product:availability"')):
            with self.subTest(new=new):
                self.assertIsNone(market.parse_product_page(URL1, meta.replace(old, new), IDENTITY, now=NOW))
        for extra in (
                '<script type="application/ld+json" type="text/plain">{"@type":"Product","offers":{"availability":"SoldOut"}}</script>',
                '<link rel="canonical" href="' + URL2 + '" href="' + URL1 + '">'):
            with self.subTest(extra=extra):
                self.assertIsNone(self.parse(extra=extra))
        self.assertIsNotNone(market.parse_product_page(URL1, meta.replace('content="80"', 'content="80" content="80"'), IDENTITY, now=NOW))

    def test_grouped_price_requires_valid_thousands_separator(self):
        for amount in ("8 0", "80 90", "1 00", "1  000", "1 000 00", "1, 50", "1 000.000,00"):
            with self.subTest(amount=amount):
                self.assertIsNone(self.parse(product(amount)))
        for amount, expected in (("1 000,50", 1000.5), ("1\u00a0000.50", 1000.5),
                                 ("12\u202f345,67", 12345.67), (" 80.00 ", 80)):
            with self.subTest(amount=amount):
                self.assertEqual(self.parse(product(amount))["price"], expected)

    def test_active_offer_requires_currency_availability_condition_and_current_date(self):
        variations = [
            {"priceCurrency": "$"}, {"priceCurrency": ""}, {"availability": "https://schema.org/SoldOut"},
            {"availability": "https://schema.org/OutOfStock"}, {"availability": "https://schema.org/PreOrder"},
            {"availability": ""}, {"price": "nuo 70"}, {"price": "70–90"}, {"price": 0},
            {"price": float("nan")}, {"price": True}, {"priceValidUntil": "2026-12-03"},
            {"validFrom": "2026-12-05"}, {"valueAddedTaxIncluded": False},
            {"businessFunction": "http://purl.org/goodrelations/v1#LeaseOut"},
            {"inventoryLevel": {"value": 0}}, {"itemCondition": "https://schema.org/DamagedCondition"},
        ]
        for values in variations:
            with self.subTest(values=values):
                self.assertIsNone(self.parse(product(**values)))
        self.assertIsNotNone(self.parse(product(priceValidUntil="2026-12-04")))
        source = self.parse(product(priceCurrency="USD"))
        self.assertEqual((source["price"], source["currency"]), (80, "USD"))

    def test_structured_inventory_vetoes_stale_instock_even_with_numeric_strings(self):
        for stock in ({"value": "0"}, {"value": "-1"}, {"value": "NaN"},
                      {"value": "Infinity"}, {"value": True}, {"value": "unknown"},
                      {"maxValue": "0"}, {"minValue": 0, "maxValue": 3},
                      {"minValue": 3, "maxValue": 2}, {"value": 4, "maxValue": 3},
                      {"value": 1, "minValue": 2}, "0"):
            with self.subTest(stock=stock):
                self.assertIsNone(self.parse(product(inventoryLevel=stock)))
        for stock in ({"value": "1"}, {"value": 3}, {"minValue": 1, "maxValue": 4},
                      {"value": "2", "minValue": 1, "maxValue": 3}):
            with self.subTest(stock=stock):
                self.assertIsNotNone(self.parse(product(inventoryLevel=stock)))

    def test_sold_page_marker_vetoes_stale_instock_jsonld(self):
        self.assertIsNone(self.parse(extra='<strong class="status">PARDUOTA</strong>'))
        self.assertIsNone(self.parse(product(title="Parduota President Teddy II CB radijo stotelė")))
        self.assertIsNone(self.parse(extra='<p>This listing was ended by the seller because the item is no longer available.</p>'))

    def test_lithuanian_inactive_status_and_split_inline_markup_veto_stale_offer(self):
        for marker in (
                "<p>Šis skelbimas nebegalioja.</p>",
                "<div>Skelbimas <strong>pašalintas</strong>!</div>",
                "<div>Prekė <span>išparduota.</span></div>",
                "<p>Skelbimo galiojimas pasibaigęs.</p>",
                "<button>Nėra sandėlyje</button>",
                "<div><b>Out</b> <span>of stock.</span></div>"):
            with self.subTest(marker=marker):
                self.assertIsNone(self.parse(extra=marker))
        for marker in (
                "<p>Jei prekė išparduota, susisiekite su mumis.</p>",
                "<div>Prekė</div><div>nebegalioja kuponas</div>",
                "<script>var message = 'Prekė išparduota';</script>",
                "<p>Prekė yra sandėlyje.</p>"):
            with self.subTest(marker=marker):
                self.assertIsNotNone(self.parse(extra=marker))

    def test_ranges_conflicting_offers_and_conflicting_metadata_are_rejected(self):
        data = product()
        data["offers"] = {"@type": "AggregateOffer", "lowPrice": "50", "highPrice": "150", "priceCurrency": "EUR"}
        self.assertIsNone(self.parse(data))
        data["offers"] = [product("50")["offers"], product("150")["offers"]]
        self.assertIsNone(self.parse(data))
        self.assertIsNone(self.parse(extra='<meta property="product:price:amount" content="150">'))

    def test_repeated_identical_product_sku_is_one_offer_but_conflicts_still_fail(self):
        data = product()
        data['sku'] = 'seller-stock-123'
        repeated = [data, copy.deepcopy(data)]
        self.assertEqual(self.parse(repeated)['price'],80)
        repeated[1]['offers']['price'] = '100'
        self.assertIsNone(self.parse(repeated))
        repeated[1] = {**copy.deepcopy(data), 'sku':'different-variant-456'}
        self.assertIsNone(self.parse(repeated))

    def test_conflicting_current_product_records_cannot_hide_inactive_offer(self):
        active = product()
        active["url"] = URL1
        for changes in ({"availability": "https://schema.org/SoldOut"},
                        {"inventoryLevel": {"value": 0}},
                        {"priceValidUntil": "2026-12-03"},
                        {"price": "120.00"}):
            inactive = copy.deepcopy(active)
            inactive["offers"].update(changes)
            for linked in (True, False):
                if not linked:
                    inactive.pop("url", None)
                with self.subTest(changes=changes, linked=linked):
                    self.assertIsNone(self.parse([active, inactive]))
        identical = copy.deepcopy(active)
        self.assertEqual(self.parse([active, identical])["price"], 80)
        other_listing = product(availability="https://schema.org/SoldOut")
        other_listing["url"] = URL2
        self.assertEqual(self.parse([active, other_listing])["price"], 80)

    def test_conflicting_current_listing_records_with_different_or_missing_title(self):
        active = product()
        active["url"] = URL1
        for title in ("President Teddy III CB radijo stotelė", "", None):
            conflicting = product(title=title, availability="https://schema.org/SoldOut")
            for link in ("url", "mainEntityOfPage"):
                conflicting[link] = URL1
                with self.subTest(title=title, link=link):
                    self.assertIsNone(self.parse([active, conflicting]))
                    self.assertIsNone(self.parse([conflicting, active]))
                conflicting.pop(link)
        unrelated = product(title="President Teddy III CB radijo stotelė")
        unrelated["url"] = URL2
        self.assertEqual(self.parse([active, unrelated])["price"], 80)

    def test_only_single_whole_item_purchase_prices_are_comparable(self):
        for changes in (
                {"unitCode": "MTR"}, {"unitText": "metras"},
                {"billingDuration": "P1M"},
                {"eligibleQuantity": {"minValue": 2, "unitCode": "C62"}},
                {"priceSpecification": {"unitCode": "KGM"}},
                {"priceSpecification": {"unitText": "m"}},
                {"priceSpecification": {"billingDuration": 12}},
                {"priceSpecification": {"billingStart": 1}},
                {"priceSpecification": {"referenceQuantity": {"value": True}}},
                {"priceSpecification": {"referenceQuantity": {"value": "NaN"}}},
                {"priceSpecification": {"referenceQuantity": {"minValue": 1, "maxValue": 5}}},
                {"priceSpecification": {"referenceQuantity": 1}},
                {"priceSpecification": None}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.parse(product(**changes)))
        for changes in (
                {"unitCode": "H87", "unitText": "vnt."},
                {"eligibleQuantity": {"minValue": 1, "maxValue": 5}},
                {"priceSpecification": {"referenceQuantity": {"value": "1", "unitCode": "EA"}}},
                {"priceSpecification": {"referenceQuantity": {"minValue": 1, "maxValue": 1}}}):
            with self.subTest(changes=changes):
                self.assertEqual(self.parse(product(**changes))["price"], 80)

    def test_nested_price_specification_must_describe_the_same_whole_purchase(self):
        for spec in (
                {"price": "8.00"},
                {"priceCurrency": "USD"},
                {"price": True},
                {"validThrough": "2026-12-03"},
                {"validFrom": "2026-12-05"},
                {"@type": "CompoundPriceSpecification"},
                {"@type": "DeliveryChargeSpecification"},
                {"priceType": "https://schema.org/StrikethroughPrice"},
                {"minPrice": 20, "maxPrice": 100},
                {"priceComponent": {"price": 8}},
                {"referenceQuantity": {"value": 1, "minValue": 1, "maxValue": 5}}):
            with self.subTest(spec=spec):
                self.assertIsNone(self.parse(product(priceSpecification=spec)))
        for spec in (
                {"@type": "UnitPriceSpecification", "price": "80.00", "priceCurrency": "EUR",
                 "referenceQuantity": {"value": 1, "unitCode": "C62"}},
                {"@type": "PriceSpecification", "price": 80, "priceCurrency": "eur",
                 "validThrough": "2026-12-04"}):
            with self.subTest(spec=spec):
                self.assertEqual(self.parse(product(priceSpecification=spec))["price"], 80)

    def test_product_and_offer_condition_must_agree(self):
        for value in ("NewCondition", "DamagedCondition", ""):
            with self.subTest(value=value):
                data = product()
                data["itemCondition"] = "https://schema.org/" + value
                self.assertIsNone(self.parse(data))
        data = product()
        data["itemCondition"] = "https://schema.org/UsedCondition"
        self.assertEqual(self.parse(data)["condition"], "used")
        del data["offers"]["itemCondition"]
        self.assertEqual(self.parse(data)["condition"], "used")

    def test_metadata_condition_cannot_contradict_original_offer(self):
        for value in ("new", "https://schema.org/NewCondition", "damaged", ""):
            with self.subTest(value=value):
                self.assertIsNone(self.parse(extra='<meta property="product:condition" content="' + value + '">'))
        for value in ("used", "https://schema.org/UsedCondition"):
            with self.subTest(value=value):
                self.assertEqual(self.parse(extra='<meta property="product:condition" content="' + value + '">')["condition"], "used")

    def test_contradictory_visible_condition_cannot_be_overridden_by_schema(self):
        for description,condition in (('Brand new in original box, never used.','UsedCondition'),
                                      ('Used in good condition.','NewCondition'),
                                      ('Gebraucht.','NewCondition')):
            data = product(condition=condition)
            data['description'] = description
            with self.subTest(description=description):
                self.assertIsNone(self.parse(data))
        for description in ('Used, like new.','Prácticamente nuevo.','Gebraucht, wie neu.'):
            data = product()
            data['description'] = description
            with self.subTest(description=description):
                self.assertEqual(self.parse(data)['condition'],'used')

    def test_lithuanian_condition_and_bundle_phrases(self):
        for description in ("Naudota, kaip nauja.", "Lyg nauja.", "Beveik nenaudota."):
            data = product()
            data["description"] = description
            with self.subTest(description=description):
                self.assertEqual(self.parse(data)["condition"], "used")
        for description in ("Nenaudota, originalioje pakuotėje.", "Visiškai nenaudotas."):
            data = product()
            data["description"] = description
            with self.subTest(description=description):
                self.assertIsNone(self.parse(data))
                data["offers"]["itemCondition"] = "https://schema.org/NewCondition"
                self.assertEqual(self.parse(data)["condition"], "new")
        for description in ("Parduodama su mikrofonu.", "Su antena."):
            data = product()
            data["description"] = description
            with self.subTest(description=description):
                self.assertIsNone(self.parse(data))
        for description in ("Tinka naudoti su mikrofonu.", "Mikrofonas nepridedamas.", "Šiuo metu nenaudojama."):
            data = product()
            data["description"] = description
            with self.subTest(description=description):
                self.assertIsNotNone(self.parse(data))

    def test_bundle_in_description_is_not_the_bare_unit_but_exclusions_are_allowed(self):
        for description in ('Includes microphone, speaker and mounting bracket.',
                            'Microphone, speaker and control head.',
                            'Met microfoon.', 'Supplied with microphone.',
                            'Microphone not included, but speaker included.'):
            data = product()
            data['description'] = description
            with self.subTest(description=description):
                self.assertIsNone(self.parse(data))
        for description in ('Microphone and speaker not included.',
                            'Works with compatible microphone and speaker.',
                            'Includes built-in speaker.'):
            data = product()
            data['description'] = description
            with self.subTest(description=description):
                self.assertIsNotNone(self.parse(data))
        self.assertIsNone(self.parse(product(title=IDENTITY['name']+' complete kit')))

    def test_offer_text_cannot_hide_condition_or_bundle_conflicts(self):
        for field in ("name", "description"):
            for note in ("Brand new in original box, never used.",
                         "Nenaudota, originalioje pakuotėje.",
                         "Includes microphone, speaker and mounting bracket.",
                         "Parduodama su mikrofonu."):
                with self.subTest(field=field, note=note):
                    self.assertIsNone(self.parse(product(**{field: note})))
            for note in ("Used, like new.", "Microphone and speaker not included.",
                         "Works with compatible microphone and speaker."):
                with self.subTest(field=field, note=note):
                    self.assertIsNotNone(self.parse(product(**{field: note})))
            with self.subTest(field=field, condition="new"):
                self.assertIsNone(self.parse(product(condition="NewCondition", **{field: "Used in good condition."})))

    def test_structured_model_and_observed_mpn_must_not_contradict_title(self):
        identity = {**IDENTITY,'search_query':'Sepura SCC3 control head',
                    'name':'Sepura SCC3 valdymo pultas','visible_codes':['300-01808']}
        data = product(title='Sepura SCC3 control head 30001808')
        data.update(model={'name':'SCC3'},mpn='300-01808',sku='unrelated-internal-stock-22')
        self.assertIsNotNone(self.parse(data,identity=identity))
        data['mpn'] = '300-000760'
        self.assertIsNone(self.parse(data,identity=identity))
        data['mpn'] = '300-01808'
        data['model']['name'] = 'SCC2'
        self.assertIsNone(self.parse(data,identity=identity))
        data = product()
        data['mpn'] = 'TEDDY-III'
        self.assertIsNone(self.parse(data))

    def test_lithuanian_colour_adjective_does_not_hide_an_exact_foreign_model(self):
        identity = {**IDENTITY,'search_query':'Sepura SCC3 spalvotas valdymo pultas',
                    'name':'Sepura SCC3 spalvotas valdymo pultas'}
        data = product(title='Sepura SCC3 colour control head')
        self.assertIsNotNone(self.parse(data,identity=identity))
        self.assertIsNone(self.parse(product(title='Sepura SCC2 colour control head'),identity=identity))

    def test_model_generation_and_accessories_do_not_become_comparables(self):
        wrong = [
            "President Barry II CB radijo stotelė", "President Teddy II+ CB radijo stotelė",
            "President Teddy III CB radijo stotelė", "Mikrofonas President Teddy II CB radijo stotelei",
            "President Teddy II CB radijo stotelės rėmelis", "Antena President Teddy II CB radijo stotelei",
            "President Teddy II CB radijo stotelės kabelis", "Nuoma President Teddy II CB radijo stotelė",
        ]
        for title in wrong:
            with self.subTest(title=title):
                self.assertIsNone(self.parse(product(title=title)))

    def test_worldwide_damaged_condition_cannot_hide_behind_used_schema(self):
        for description in ("Gebraucht, defekt", "Aansluitkabels zijn afgeknipt", "Equipo averiado para piezas", "Appareil en panne"):
            data = product()
            data["description"] = description
            with self.subTest(description=description):
                self.assertIsNone(self.parse(data))

    def test_seller_damage_notes_in_metadata_or_structured_description_veto_offer(self):
        for field in ("description", "og:description", "twitter:description", "product:description"):
            with self.subTest(field=field):
                extra = '<meta name="' + field + '" content="Pažeistas korpusas">'
                self.assertIsNone(self.parse(extra=extra))
        data = product()
        data["description"] = "Korozija ant kontaktų"
        self.assertIsNone(self.parse(data))
        meta = '<h1>President Teddy II CB radijo stotelė</h1><meta property="og:type" content="product"><meta property="product:price:amount" content="80"><meta property="product:price:currency" content="EUR"><meta property="product:availability" content="in stock">'
        self.assertIsNotNone(market.parse_product_page(URL1, meta, IDENTITY, now=NOW))
        self.assertIsNone(market.parse_product_page(URL1, meta + '<meta property="og:description" content="Broken housing">', IDENTITY, now=NOW))
        self.assertIsNotNone(self.parse(extra='<meta name="description" content="Veikimas nepatikrintas">'))

    def test_explicit_no_defects_is_not_damage_but_real_defects_still_veto(self):
        # A Lithuanian RCD 310 seller used this affirmative clause. Fixture
        # only: active status and price still require the original offer.
        identity = dict(name="VW RCD 310 magnetola", visible_codes=["RCD 310"],
                        kind="part", confidence="high", condition="used")
        note = "Puikiai veikia, puikios būklės, be defektų, skaito MP3."
        data = product("50", title="VW radija RCD - 310")
        data["description"] = note
        self.assertEqual(self.parse(data, identity=identity)["price"], 50)
        self.assertEqual(self.parse(product("50", title="VW radija RCD - 310"),
                         identity=identity, extra='<meta name="description" content="' +
                         html.escape(note, quote=True) + '">')["price"], 50)
        for note in ("Be defektų, bet neveikia", "Be matomų defektų, pažeistas korpusas",
                     "Ne be defektų", "Nežinau ar be defektų", "Be defektų?",
                     "Be defektų, prekė jau parduota", "Su defektu"):
            with self.subTest(note=note):
                data["description"] = note
                self.assertIsNone(self.parse(data, identity=identity))

    def test_ended_seller_notes_veto_stale_in_stock_metadata(self):
        for note in ("Prekė jau parduota. Dėkojame.", "Skelbimas nebegalioja.", "Item has been sold.", "Parduota"):
            with self.subTest(note=note):
                data = product()
                data["description"] = note
                self.assertIsNone(self.parse(data))
                self.assertIsNone(self.parse(extra='<meta property="og:description" content="' + html.escape(note, quote=True) + '">'))
                self.assertIsNone(self.parse(product(description=note)))
        for note in ("Pažeistas korpusas", "Appareil en panne", "Broken housing"):
            with self.subTest(note=note):
                self.assertIsNone(self.parse(product(description=note)))
        self.assertIsNotNone(self.parse(product(description="Veikimas nepatikrintas")))
        self.assertIsNotNone(self.parse(product(description="Parduodama radijo stotelė")))

    def test_model_in_url_or_recommendation_is_not_enough(self):
        self.assertIsNone(self.parse(product(title="President Harry CB radijo stotelė")))
        data = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": product()}]}
        self.assertIsNone(self.parse(data))
        data = {"@type": "ProductGroup", "name": IDENTITY["name"], "hasVariant": [product()]}
        self.assertIsNone(self.parse(data))

    def test_graph_product_link_must_belong_to_current_page(self):
        data = product()
        data["url"] = URL2
        self.assertIsNone(self.parse(data))
        data["url"] = URL1
        graph = {"@graph": [{"@type": "WebPage", "url": URL1}, data]}
        self.assertIsNotNone(self.parse(graph))

    def test_unrelated_h1_prevents_embedded_recommendation_price(self):
        self.assertIsNone(self.parse(product(), title="President radijo stotelių katalogas"))

    def test_visible_model_code_is_checked_even_if_query_omits_it(self):
        identity = {**IDENTITY, "visible_codes": ["TX-1234"]}
        self.assertIsNone(self.parse(identity=identity))
        self.assertIsNotNone(self.parse(product(title=IDENTITY["name"] + " TX-1234"), identity=identity))

    def test_hose_clamp_and_different_car_generation_are_rejected(self):
        identity = {**IDENTITY, "name": "BMW F10 aušinimo žarna", "search_query": "BMW F10 aušinimo žarna"}
        self.assertIsNotNone(self.parse(product(title="BMW F10 aušinimo žarna"), identity=identity))
        self.assertIsNone(self.parse(product(title="BMW F10 aušinimo žarnos apkaba"), identity=identity))
        self.assertIsNone(self.parse(product(title="BMW F30 aušinimo žarna"), identity=identity))

    def test_multi_item_pack_and_other_car_year_are_not_equivalent(self):
        self.assertIsNone(self.parse(product(title=IDENTITY["name"] + " 2 vnt.")))
        identity = {**IDENTITY, "name": "BMW 530d 2010", "search_query": "BMW 530d 2010", "kind": "car"}
        self.assertIsNone(self.parse(product(title="BMW 530d 2020"), identity=identity))
        self.assertIsNotNone(self.parse(product(title="BMW 530d 2010"), identity=identity))

    def test_meta_fallback_is_product_only_active_eur_and_single_price(self):
        source = '<h1>President Teddy II CB radijo stotelė</h1>'
        meta = '<meta property="og:type" content="product"><meta property="product:price:amount" content="89.90"><meta property="product:price:currency" content="EUR"><meta property="product:availability" content="in stock"><meta property="product:condition" content="used">'
        result = market.parse_product_page(URL1, source + meta, IDENTITY, now=NOW)
        self.assertEqual(result["price"], 89.9)
        self.assertEqual(result["evidence"], "product_meta")
        self.assertEqual(result["condition"], "used")
        for changed in (meta.replace('content="product"', 'content="website"'), meta.replace('content="in stock"', 'content="out of stock"'), meta + '<meta property="product:price:amount" content="5">'):
            self.assertIsNone(market.parse_product_page(URL1, source + changed, IDENTITY, now=NOW))

    def test_original_canonical_link_is_preserved_and_cross_host_canonical_rejected(self):
        result = self.parse(canonical=URL1 + "?utm_source=search")
        self.assertEqual(result["url"], URL1)
        self.assertIsNone(self.parse(canonical=URL2))

    def test_multiple_canonical_declarations_cannot_hide_conflicting_listing(self):
        same_host_other = URL1.replace("12345678", "12345679")
        for conflicting in (same_host_other, URL2, "", "javascript:alert(1)"):
            for first, second in ((URL1, conflicting), (conflicting, URL1)):
                with self.subTest(first=first, second=second):
                    extra = '<link rel="canonical" href="' + html.escape(second, quote=True) + '">'
                    document = page(canonical=first, extra=extra)
                    if not first:
                        document = document.replace("<head>", '<head><link rel="canonical" href="">')
                    self.assertIsNone(market.parse_product_page(URL1, document, IDENTITY, now=NOW))
        document = page(canonical=URL1, extra='<link rel="canonical" href="' + URL1 + '?utm_source=fixture">')
        self.assertEqual(market.parse_product_page(URL1, document, IDENTITY, now=NOW)["price"], 80)

    def test_no_per_metre_or_net_price_substitution(self):
        self.assertIsNone(self.parse(product(priceSpecification={"referenceQuantity": {"value": 1, "unitCode": "MTR"}})))
        self.assertIsNone(self.parse(product(priceSpecification={"valueAddedTaxIncluded": False})))
        # A conflicting historical price specification is deliberately
        # rejected rather than relying on one of two declared amounts.
        self.assertIsNone(self.parse(product(priceSpecification={"price": "120.00", "priceType": "https://schema.org/StrikethroughPrice"})))

    def test_primary_offer_explicit_range_component_or_price_type_is_not_current_price(self):
        for changes in (
                {"priceType": "https://schema.org/StrikethroughPrice"},
                {"priceType": "https://schema.org/ListPrice"},
                {"minPrice": 20}, {"maxPrice": 100},
                {"priceComponent": {"price": 8}},
                {"priceSpecification": [{"price": 80}, {"price": 120, "priceType": "https://schema.org/StrikethroughPrice"}]}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.parse(product(**changes)))
        self.assertEqual(self.parse(product(priceSpecification=[{"price": 80, "priceCurrency": "EUR"}, {"unitCode": "C62"}]))["price"], 80)


class EstimateTests(unittest.TestCase):
    def estimate_pages(self, pages, *, identity=None, hits=None, fx=None):
        hits = hits if hits is not None else [{"href": url, "title": "Search result", "body": "99 €"} for url in pages]
        def fetch(url, deadline, **options):
            if url == market.ECB_URL:
                return (url, fx or ecb_xml()) if fx is not False else None
            return (url, pages[url]) if url in pages else None
        with patch.object(market, "_lookup", return_value=hits), patch.object(market, "_fetch_page", side_effect=fetch), patch.object(market, "_FX_CACHE", None):
            return market.estimate(identity or IDENTITY)

    def test_two_original_used_offers_yield_median_and_eighty_percent(self):
        result = self.estimate_pages({URL1: page(product("80")), URL2: page(product("100"))})
        self.assertEqual(result["pricing_state"], "ready")
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        self.assertEqual(len(result["sources"]), 2)
        self.assertTrue(all(source["verified"] for source in result["sources"]))
        self.assertFalse(any("admin_confirmed" in source for source in result["sources"]))

    def test_car_missing_exact_year_or_condition_does_not_search(self):
        car = dict(IDENTITY, name="Volkswagen Transporter T5", kind="car", condition="used")
        for query, condition, message in (
                ("Volkswagen Transporter T5", "used", "metai nepatvirtinti"),
                ("Volkswagen Transporter T5 2003–2009", "used", "metai nepatvirtinti"),
                ("Volkswagen Transporter T5 2007", "used_unknown", "būklė nepatvirtinta")):
            with self.subTest(query=query, condition=condition), patch.object(market, "_run") as run:
                result = market.estimate(dict(car, search_query=query, condition=condition))
                run.assert_not_called()
                self.assertEqual((result["market"], result["quick"]), (None, None))
                self.assertEqual(result["pricing_state"], "needs_price")
                self.assertIn(message, result["notice"])

    def test_single_year_car_search_can_price_two_matching_originals(self):
        query = "Volkswagen Transporter 2007"
        car = dict(IDENTITY, name=query, search_query=query, kind="car", condition="used")
        first = "https://autoplius.lt/skelbimai/volkswagen-transporter-2007-12345678.html"
        second = "https://autogidas.lt/skelbimas/volkswagen-transporter-2007-98765432.html"
        first_offer = product("2100", title="Volkswagen Transporter 2007-12")
        second_offer = product("2400", title="Volkswagen Transporter 2007-10")
        for offer in (first_offer, second_offer):
            offer["@type"] = "Car"
            offer["description"] = "Naudotas automobilis, važiuoja, techninė apžiūra galioja."
        self.assertIsNone(self.estimate_pages({first: page(first_offer)}, identity=car)["market"])
        result = self.estimate_pages({first: page(first_offer), second: page(second_offer)}, identity=car)
        self.assertEqual((result["market"], result["quick"]), (2250, 1800))
        second_offer["name"] = "Volkswagen Transporter 2007–2009"
        self.assertIsNone(self.estimate_pages({first: page(first_offer), second: page(second_offer)},
                                              identity=car)["market"])

    def test_slow_search_still_leaves_time_to_verify_original_offers(self):
        clock = [100.0]
        budgets = []

        def execute(tasks, deadline):
            budgets.append(deadline)
            if len(budgets) == 1:
                # The search engines consume their entire allowed stage.
                clock[0] = deadline
                return [[{"href": URL1}, {"href": URL2}]]
            self.assertGreaterEqual(deadline - clock[0], 15)
            self.assertTrue(all(args[1] > clock[0] for _, args in tasks))
            return [(URL1, page(product("80"))), (URL2, page(product("100")))]

        with patch.object(market.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(market, "_run", side_effect=execute):
            result = market.estimate(IDENTITY)
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        self.assertEqual(len(budgets), 2)
        self.assertLessEqual(budgets[1] - 100, 40)

    def test_revoked_permission_while_waiting_for_executor_prevents_dispatch(self):
        allowed = [True]
        def permission():
            if not allowed[0]:
                raise RuntimeError("cancelled")
        def execute(tasks, deadline):
            # Simulate the owner cancelling after submission, before the pool
            # has started either of the queued search-engine requests.
            allowed[0] = False
            for fn, args in tasks:
                with self.assertRaises(RuntimeError):
                    fn(*args)
            return []
        with patch.object(market, "_run", side_effect=execute), \
             patch.object(market, "_lookup") as lookup, \
             patch.object(market, "_fetch_page") as fetch:
            with self.assertRaises(RuntimeError):
                market.estimate(IDENTITY, permission=permission)
            lookup.assert_not_called()
            fetch.assert_not_called()

    def test_revoked_permission_during_automatic_provider_setup_prevents_dispatch(self):
        import time
        from unittest.mock import Mock
        allowed = [True]
        client = Mock()

        def permission():
            if not allowed[0]:
                raise RuntimeError("cancelled")

        def setup(*args, **kwargs):
            allowed[0] = False
            return client

        with patch("ddgs.DDGS", side_effect=setup):
            with self.assertRaises(RuntimeError):
                market._lookup("private model", time.monotonic() + 10, permission=permission)
        client.text.assert_not_called()

    def test_automatic_provider_setup_cannot_dispatch_after_deadline(self):
        from unittest.mock import Mock
        clock = [100.0]
        client = Mock()

        def setup(*args, **kwargs):
            clock[0] = 106.0
            return client

        with patch.object(market.time, "monotonic", side_effect=lambda: clock[0]), \
             patch("ddgs.DDGS", side_effect=setup):
            self.assertEqual(market._lookup("private model", 105.0), [])
        client.text.assert_not_called()

    def test_even_median_rounding_is_in_cents(self):
        result = self.estimate_pages({URL1: page(product("21.51")), URL2: page(product("25.50"))})
        self.assertEqual((result["market"], result["quick"]), (23.51, 18.81))

    def test_new_retail_is_not_synthesized_into_used_market_value(self):
        pages = {URL1: page(product("80")), URL2: page(product("100")), URL3: page(product("250", condition="NewCondition"))}
        result = self.estimate_pages(pages)
        self.assertEqual(result["market"], 90)
        self.assertEqual({source["condition"] for source in result["sources"]}, {"used"})
        pages = {URL1: page(product("100", condition="NewCondition")), URL2: page(product("120", condition="NewCondition"))}
        result = self.estimate_pages(pages)
        self.assertEqual(result["pricing_state"], "needs_price")
        self.assertIsNone(result["market"])
        self.assertIsNone(result["quick"])
        self.assertEqual(len(result["sources"]), 2)
        result = self.estimate_pages(pages, identity={**IDENTITY, "condition": "new"})
        self.assertEqual(result["market"], 110)

    def test_unknown_condition_cannot_count_as_used(self):
        data = product()
        del data["offers"]["itemCondition"]
        result = self.estimate_pages({URL1: page(data), URL2: page(data)})
        self.assertIsNone(result["market"])
        data["description"] = "Naudota radijo stotelė."
        self.assertEqual(self.estimate_pages({URL1: page(data), URL2: page(data)})["market"], 80)

    def test_unknown_owner_condition_is_not_silently_assumed_used(self):
        for condition in ('unknown',None,'damaged'):
            with self.subTest(condition=condition),patch.object(market,'_lookup') as lookup:
                result = market.estimate({**IDENTITY,'condition':condition})
                self.assertIsNone(result['market'])
                self.assertIsNone(result['quick'])
                self.assertIn('būklė',result['notice'])
                lookup.assert_not_called()

    def test_new_item_searches_new_offers_and_preserves_exact_model(self):
        with patch.object(market,'_lookup',return_value=[]) as lookup:
            market.estimate({**IDENTITY,'condition':'new'})
        self.assertEqual(lookup.call_count,2)
        for call in lookup.call_args_list:
            self.assertIn('new',call.args[0])
            self.assertNotIn('used',call.args[0])
            self.assertIn('teddy',call.args[0].lower())

    def test_large_original_currency_amount_is_bounded_after_eur_conversion(self):
        result = self.estimate_pages({URL1:page(product('1500000',priceCurrency='JPY'))},
                                     fx=ecb_xml(rates={'JPY':'150'}))
        self.assertIsNone(result['market'])
        self.assertIsNone(result['quick'])
        self.assertEqual(result['pricing_state'], 'needs_price')
        self.assertEqual(result['sources'], [
            {'url': URL1, 'title': 'Search result', 'verified': False}])
        self.assertNotIn('price', result['sources'][0])
        self.assertNotIn('original_currency', result['sources'][0])

    def test_recognized_damage_vetoes_usable_condition_before_external_search(self):
        for changes in (
                {"description": "Įtrūkusi detalė"},
                {"description": "Pažeistas korpusas"},
                {"uncertainties": ["Galimai neveikia"]},
                {"search_query": "President Teddy II broken"},
                {"name": "President Teddy II su defektu"},
                {"description": "Appareil en panne"},
                {"uncertainties": ["Gebraucht, beschädigt"]}):
            with self.subTest(changes=changes):
                identity = dict(IDENTITY, **changes)
                with patch.object(market, "_run") as run:
                    result = market.estimate(identity)
                run.assert_not_called()
                self.assertIsNone(result["market"])
                self.assertIsNone(result["quick"])
                self.assertEqual(result["sources"], [])
                self.assertEqual(result["pricing_state"], "needs_price")
                self.assertIn("galima žala", result["notice"])

    def test_recognition_without_visible_defects_can_find_verified_offers(self):
        identity = dict(IDENTITY, description="Naudota stotelė, be matomų defektų.")
        result = self.estimate_pages({URL1: page(product("80")), URL2: page(product("100"))},
                                     identity=identity)
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        for description in ("Be matomų defektų, bet neveikia", "Nežinau ar be defektų",
                            "Be defektų?"):
            with self.subTest(description=description), patch.object(market, "_run") as run:
                result = market.estimate(dict(identity, description=description))
                run.assert_not_called()
                self.assertIsNone(result["market"])
                self.assertIsNone(result["quick"])

    def test_search_prices_alone_never_count_and_failed_pages_preserve_missing_state(self):
        hits = [{"href": URL1, "title": IDENTITY["name"] + " 20 €", "price": 20},
                {"href": URL2, "title": IDENTITY["name"] + " 30 €", "price": 30}]
        result = self.estimate_pages({}, hits=hits)
        self.assertIsNone(result["market"])
        self.assertIsNone(result["quick"])
        self.assertEqual(result["sources"], [
            {"url":URL1, "title":IDENTITY["name"]+" 20 €", "verified":False},
            {"url":URL2, "title":IDENTITY["name"]+" 30 €", "verified":False}])
        self.assertTrue(all("price" not in source for source in result["sources"]))
        self.assertIn("nepatikrinti",result["notice"])
        self.assertEqual(result["pricing_state"], "needs_price")

    def test_canonical_duplicates_do_not_satisfy_two_comparables(self):
        duplicate = URL1.replace("president-teddy-ii-cb-radio", "tas-pats-president-teddy")
        result = self.estimate_pages({URL1: page(), duplicate: page(canonical=URL1)})
        self.assertEqual(result["market"], 80)
        self.assertEqual(len(result["sources"]), 1)
        self.assertTrue(result["preliminary"])
        self.assertEqual(result["comparable_count"], 1)

    def test_fetched_canonical_snapshots_conflict_in_either_order(self):
        # Distinct candidate URLs may resolve to the same canonical listing.
        alias = URL1.replace("12345678", "12345679")
        original = page(product("80"), canonical=URL1)
        for conflicting in (page(product("120"), canonical=URL1),
                            page(product("80", condition="NewCondition"), canonical=URL1),
                            page(product("80", title="CB radijo stotelė President Teddy II"), canonical=URL1)):
            for pages in ({URL1: original, alias: conflicting},
                          {alias: conflicting, URL1: original}):
                with self.subTest(pages=list(pages)):
                    result = self.estimate_pages({**pages, URL2: page(product("100"))})
                    self.assertIsNone(result["market"])
                    self.assertIsNone(result["quick"])
                    self.assertEqual(result["pricing_state"], "needs_price")
                    self.assertEqual(len(result["sources"]), 3)
                    disputed = [s for s in result["sources"] if market._key(s["url"]) == market._key(URL1)]
                    self.assertEqual(len(disputed), 2)
                    self.assertTrue(all(s["verified"] is False and "price" not in s for s in disputed))
                    independent = [s for s in result["sources"] if market._key(s["url"]) == market._key(URL2)]
                    self.assertEqual(len(independent), 1)
                    self.assertIs(independent[0]["verified"], True)
                    self.assertIn("prieštarauja", result["notice"])

    def test_rejected_canonical_snapshot_cannot_hide_behind_active_alias(self):
        alias = URL1.replace("12345678", "12345679")
        original = page(product("80"), canonical=URL1)
        for rejected in (page(product("80", availability="https://schema.org/SoldOut"), canonical=URL1),
                         page(product("80", priceCurrency="USD"), canonical=URL1),
                         page(product("80"), canonical=URL1, extra="<p>Parduota</p>")):
            for pages in ({URL1: original, alias: rejected},
                          {alias: rejected, URL1: original}):
                with self.subTest(pages=list(pages), rejected=rejected):
                    result = self.estimate_pages({**pages, URL2: page(product("100"))})
                    self.assertIsNone(result["market"])
                    self.assertIsNone(result["quick"])
                    self.assertEqual(result["pricing_state"], "needs_price")
                    disputed = [s for s in result["sources"] if market._key(s["url"]) == market._key(URL1)]
                    self.assertEqual(len(disputed), 1)
                    self.assertFalse(disputed[0]["verified"])
                    self.assertNotIn("price", disputed[0])
                    self.assertIn("prieštarauja", result["notice"])

    def test_unavailable_alias_does_not_invalidate_independent_verified_offers(self):
        alias = URL1.replace("12345678", "12345679")
        result = self.estimate_pages({URL1: page(product("80")),
                                      alias: '<html>cf-chl-challenge</html>',
                                      URL2: page(product("100"))})
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        self.assertEqual(result["comparable_count"], 2)

    def test_fetched_identical_canonical_snapshots_count_once(self):
        alias = URL1.replace("12345678", "12345679")
        result = self.estimate_pages({URL1: page(product("80")),
                                      alias: page(product("80"), canonical=URL1),
                                      URL2: page(product("100"))})
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        self.assertEqual(result["comparable_count"], 2)
        self.assertEqual(len(result["sources"]), 2)

    def test_unidentified_sepura_head_is_not_priced_like_complete_radio(self):
        identity = {**IDENTITY, "name": "Sepura TETRA radijo valdymo pultas", "search_query": "Sepura TETRA radijo valdymo pultas"}
        before = copy.deepcopy(identity)
        with patch.object(market, "_lookup") as lookup:
            result = market.estimate(identity)
        lookup.assert_not_called()
        self.assertIsNone(result["market"])
        self.assertEqual(identity, before)
        self.assertIn("modelis", result["notice"])

    def test_low_confidence_does_not_trigger_speculative_search(self):
        with patch.object(market, "_lookup") as lookup:
            result = market.estimate({**IDENTITY, "confidence": "low"})
        lookup.assert_not_called()
        self.assertIsNone(result["market"])

    def test_queries_are_neutral_for_non_automotive_radio(self):
        with patch.object(market, "_lookup", return_value=[]) as lookup:
            market.estimate(IDENTITY)
        queries = [call.args[0] for call in lookup.call_args_list]
        self.assertEqual(len(queries), 2)
        self.assertTrue(all("president teddy ii" in query.lower() for query in queries))
        self.assertFalse(any("autodetal" in query or "naudota detalė" in query for query in queries))
        self.assertTrue(all("site:.lt" in query for query in queries))

    def test_confirmed_oem_discovery_gets_original_page_budget(self):
        code = "281154759R"
        identity = {**IDENTITY, "name": "Dacia radijas " + code,
                    "search_query": "Dacia radijas " + code,
                    "visible_codes": [code]}
        title = "Dacia radijas " + code
        original = "https://example.lt/used-part/" + code.lower()
        broad = [{"href": f"https://example.lt/search-{i}", "title": title}
                 for i in range(market.MAX_PAGES)]
        queries = []
        def lookup(query, deadline, **options):
            queries.append(query)
            if query == '"' + code + '" site:.lt':
                return [{"href": original, "title": title, "price": 1}]
            return broad
        def fetch(url, deadline, **options):
            if url == original:
                return url, page(product("85", title=title))
            return None
        with patch.object(market, "_lookup", side_effect=lookup), \
             patch.object(market, "_fetch_page", side_effect=fetch):
            result = market.estimate(identity)
        self.assertIn('"' + code + '" site:.lt', queries)
        self.assertEqual((result["market"], result["quick"]), (85, 68))
        self.assertTrue(result["preliminary"])
        self.assertEqual([source["url"] for source in result["sources"]], [original])

    def test_wide_spread_remains_review_only(self):
        result = self.estimate_pages({URL1: page(product("20")), URL2: page(product("200"))})
        self.assertIsNone(result["market"])
        self.assertEqual(len(result["sources"]), 2)
        self.assertIn("skiriasi", result["notice"])

    def test_foreign_eur_and_non_eur_offers_cannot_contaminate_local_median(self):
        result = self.estimate_pages({
            URL1: page(product("80")), URL2: page(product("100")),
            "https://radio-store.com/products/teddy-ii": page(product("1")),
            "https://radio-store.co.uk/products/teddy-ii": page(product("200", priceCurrency="GBP")),
            URL3: page(product("100", priceCurrency="USD")),
        })
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        self.assertEqual({source["url"] for source in result["sources"]}, {URL1, URL2})

    def test_foreign_only_results_do_not_create_local_price(self):
        result = self.estimate_pages({"https://radio-store.com/products/teddy-ii": page(product("125"))})
        self.assertIsNone(result["market"])
        self.assertEqual(result["sources"], [])

    def test_local_hit_redirecting_abroad_cannot_supply_price(self):
        with patch.object(market, "_lookup", return_value=[{"href": URL1}]), \
             patch.object(market, "_fetch_page", return_value=("https://foreign.com/radio", page())):
            result = market.estimate(IDENTITY)
        self.assertIsNone(result["market"])
        self.assertEqual(result["sources"], [])

    def test_one_exact_used_scc3_offer_is_explicitly_preliminary(self):
        identity = {**IDENTITY, "name": "Sepura SCC3 valdymo pultas", "search_query": "Sepura SCC3 valdymo pultas", "confidence": "medium"}
        url = "https://radio-store.lt/sepura-scc3"
        result = self.estimate_pages({url: page(product("110", title="Sepura SCC3 Bedienteil"))}, identity=identity)
        self.assertEqual((result["market"], result["quick"]), (110, 88))
        self.assertTrue(result["preliminary"])
        self.assertEqual(result["comparable_count"], 1)
        self.assertIn("vieną", result["notice"])
        for title in ("Sepura SCC2 Bedienteil", "Sepura SCC3 complete radio", "Sepura SCC3 control head with microphone"):
            with self.subTest(title=title):
                self.assertIsNone(self.estimate_pages({url: page(product("50", title=title))}, identity=identity)["market"])

    def test_one_generic_car_family_is_not_an_exact_part(self):
        identity = {**IDENTITY, "name": "BMW F10 aušinimo žarna", "search_query": "BMW F10 aušinimo žarna"}
        result = self.estimate_pages({URL1: page(product(title=identity["name"]))}, identity=identity)
        self.assertIsNone(result["market"])

    def test_ebay_locale_mirrors_are_one_offer(self):
        urls = ["https://www.ebay.com/itm/123456789012", "https://www.ebay.co.uk/itm/123456789012"]
        result = self.estimate_pages({url: page() for url in urls})
        self.assertIsNone(result["market"])
        self.assertEqual(result["sources"], [])


class ExchangeRateTests(unittest.TestCase):
    def test_ecb_schema_date_and_positive_rates_are_required(self):
        value = market.parse_ecb_rates(ecb_xml())
        self.assertEqual(value["rates"]["GBP"], Decimal("0.84"))
        today = datetime.now(timezone.utc).date()
        invalid = [ecb_xml((today - timedelta(days=8)).isoformat()),
                   ecb_xml((today + timedelta(days=1)).isoformat()),
                   ecb_xml(rates={"GBP": "0"}), ecb_xml(rates={"USD": "NaN"}),
                   ecb_xml(rates={"EUR": "1"}), ecb_xml().replace("eurofxref", "untrusted"),
                   '<!DOCTYPE x [<!ENTITY x "bad">]>' + ecb_xml()]
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises((ValueError, market.ElementTree.ParseError)):
                market.parse_ecb_rates(raw)

    def test_ecb_cache_has_fixed_https_endpoint_and_disallows_redirects(self):
        with patch.object(market, "_FX_CACHE", None), patch.object(market, "_fetch_page", return_value=(market.ECB_URL, ecb_xml())) as fetch:
            first = market._exchange_rates(time.monotonic() + 1)
            second = market._exchange_rates(time.monotonic() + 1)
            self.assertIs(first, second)
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[0], market.ECB_URL)
            self.assertFalse(fetch.call_args.kwargs["redirects"])
            self.assertEqual(fetch.call_args.kwargs["max_bytes"], 64000)


class SafeFetchTests(unittest.TestCase):
    def test_only_public_dns_https_product_urls(self):
        bad = [
            "http://www.varle.lt/product", "https://metadata.google.internal/product", "https://localhost/product",
            "https://service.local/product", "https://1.1.1.1/product", "https://2130706433/product",
            "https://127.0.0.1/product", "https://[::1]/product", "https://varle.lt:444/product",
            "https://user:password@varle.lt/product", "https://www.varle.lt/search/?q=radio",
            "https://www.varle.lt/product?url=http://127.0.0.1/", "https://www.varle.lt/",
        ]
        for url in bad:
            with self.subTest(url=url), patch.object(socket, "getaddrinfo") as resolve:
                with self.assertRaises(ValueError):
                    market._fetch_page(url, time.monotonic() + 1)
                resolve.assert_not_called()
        for url in ("https://shop.com/product", "https://shop.co.uk/product", "https://shop.de/product", "https://shop.nl/product"):
            self.assertEqual(market._url(url), url)

    def test_private_or_mixed_dns_answers_are_rejected_before_connection(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
        for answers in ([private], [public, private]):
            with self.subTest(answers=answers), patch.object(socket, "getaddrinfo", return_value=answers), patch.object(market, "_PinnedHTTPS") as connection:
                with self.assertRaises(ValueError):
                    market._fetch_page(URL2, time.monotonic() + 1)
                connection.assert_not_called()

    def test_redirect_to_untrusted_host_is_not_followed(self):
        class Redirect:
            status = 302
            def close(self):
                pass
            def getheader(self, name, default=None):
                return "https://127.0.0.1/private" if name == "Location" else default
        with patch.object(market, "_public_address", return_value="1.1.1.1"), patch.object(market, "_PinnedHTTPS") as connection:
            connection.return_value.getresponse.return_value = Redirect()
            with self.assertRaises(ValueError):
                market._fetch_page(URL2, time.monotonic() + 1)
            self.assertEqual(connection.call_count, 1)
            connection.return_value.close.assert_called_once()

    def test_local_offer_redirect_abroad_is_not_requested(self):
        for target in ("https://foreign.com/radio", "https://shop.lt.foreign.com/radio"):
            with self.subTest(target=target), \
                 patch.object(market, "_public_address", return_value="1.1.1.1") as dns, \
                 patch.object(market, "_PinnedHTTPS") as connection:
                response = connection.return_value.getresponse.return_value
                response.status = 302
                response.getheader.return_value = target
                self.assertIsNone(market._fetch_page(URL2, time.monotonic() + 1))
                dns.assert_called_once()
                connection.assert_called_once()
                connection.return_value.request.assert_called_once()
                response.close.assert_called_once()
                connection.return_value.close.assert_called_once()

    def test_missing_ambiguous_or_self_redirect_does_not_repeat_request(self):
        from io import BytesIO
        from http.client import HTTPResponse

        class Wire:
            def __init__(self, data):
                self.data = data
            def makefile(self, *args, **kwargs):
                return BytesIO(self.data)

        for headers in (b"", b"Location: \r\n",
                        b"Location: #fragment\r\n",
                        b"Location: " + URL2.encode("ascii") + b"\r\n",
                        b"Location: /first\r\nLocation: /second\r\n",
                        b"Location: /bad path\r\n"):
            with self.subTest(headers=headers), \
                 patch.object(market, "_public_address", return_value="1.1.1.1") as dns, \
                 patch.object(market, "_PinnedHTTPS") as connection:
                response = HTTPResponse(Wire(b"HTTP/1.1 302 Found\r\nContent-Length: 0\r\n" + headers + b"\r\n"))
                response.begin()
                connection.return_value.getresponse.return_value = response
                self.assertIsNone(market._fetch_page(URL2, time.monotonic() + 1))
                dns.assert_called_once()
                connection.return_value.request.assert_called_once()
                connection.return_value.close.assert_called_once()
                self.assertTrue(response.closed)

    def test_redirect_cycle_is_stopped_before_repeating_dns_or_request(self):
        other = "https://another-store.lt/product"
        with patch.object(market, "_public_address", return_value="1.1.1.1") as dns, \
             patch.object(market, "_PinnedHTTPS") as connection:
            from unittest.mock import Mock
            responses = [Mock(status=302), Mock(status=302)]
            responses[0].getheader.return_value = other
            responses[1].getheader.return_value = URL2
            connection.return_value.getresponse.side_effect = responses
            self.assertIsNone(market._fetch_page(URL2, time.monotonic() + 1))
            self.assertEqual(dns.call_count, 2)
            self.assertEqual(connection.return_value.request.call_count, 2)
            self.assertEqual(connection.return_value.close.call_count, 2)
            for response in responses:
                response.close.assert_called_once()

    def test_revocation_after_dns_prevents_http_request(self):
        allowed = [True]
        def permission():
            if not allowed[0]:
                raise RuntimeError("cancelled")
        def resolve(host):
            allowed[0] = False
            return "1.1.1.1"
        with patch.object(market, "_public_address", side_effect=resolve), \
             patch.object(market, "_PinnedHTTPS") as connection:
            with self.assertRaises(RuntimeError):
                market._fetch_page(URL2, time.monotonic() + 1, permission=permission)
            connection.assert_not_called()

    def test_revocation_after_redirect_prevents_followup_dns_and_request(self):
        allowed = [True]
        def permission():
            if not allowed[0]:
                raise RuntimeError("cancelled")
        class Redirect:
            status = 302
            def close(self):
                pass
            def getheader(self, name, default=None):
                if name == "Location":
                    allowed[0] = False
                    return "https://another-store.lt/product"
                return default
        with patch.object(market, "_public_address", return_value="1.1.1.1") as dns, \
             patch.object(market, "_PinnedHTTPS") as connection:
            connection.return_value.getresponse.return_value = Redirect()
            with self.assertRaises(RuntimeError):
                market._fetch_page(URL2, time.monotonic() + 1, permission=permission)
            dns.assert_called_once()
            connection.assert_called_once()
            connection.return_value.request.assert_called_once()
            connection.return_value.close.assert_called_once()

    def test_global_host_that_resolves_to_private_address_is_rejected(self):
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))
        with patch.object(socket, "getaddrinfo", return_value=[private]), patch.object(market, "_PinnedHTTPS") as connection:
            with self.assertRaises(ValueError):
                market._fetch_page("https://arbitrary-product-store.com/product", time.monotonic() + 1)
            connection.assert_not_called()

    def test_only_complete_unambiguous_http_bodies_become_price_evidence(self):
        from io import BytesIO
        from http.client import HTTPResponse

        class Wire:
            def __init__(self, data):
                self.data = data
            def makefile(self, *args, **kwargs):
                return BytesIO(self.data)

        body = page().encode("utf-8")
        length = str(len(body)).encode("ascii")
        chunk = format(len(body), "x").encode("ascii") + b"\r\n" + body + b"\r\n"
        cases = [
            (b"Content-Length: " + length, body, True),
            (b"Content-Length: " + length + b"\r\nWarning: 110 cache \"Response is stale\"", body, False),
            (b"Content-Length: " + length + b"\r\nWarning: 111 cache \"Revalidation failed\"", body, False),
            (b"Content-Length: " + length + b"\r\nWarning: 214 cache \"Transformation applied\"", body, True),
            (b"Content-Length: " + length + b"\r\nContent-Type: application/json", body, False),
            (b"Content-Length: " + str(len(body) + 60).encode("ascii"), body, False),
            (b"Content-Length: " + length + b"\r\nContent-Length: " + length, body, False),
            (b"Transfer-Encoding: chunked\r\nContent-Length: " + length, chunk + b"0\r\n\r\n", False),
            (b"Transfer-Encoding: gzip", body, False),
            (b"Transfer-Encoding: chunked", chunk + b"0\r\n\r\n", True),
            (b"Transfer-Encoding: chunked", chunk, False),
            (b"Content-Length: ", body, False),
            (b"X-Test: close-delimited", body, False),
            (b"Content-Length: " + str(len(body) + 1).encode("ascii"), body + b"\xff", False),
        ]
        for headers, payload, accepted in cases:
            with self.subTest(headers=headers, accepted=accepted):
                response = HTTPResponse(Wire(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                    b"Connection: close\r\n" + headers + b"\r\n\r\n" + payload))
                response.begin()
                with patch.object(market, "_public_address", return_value="1.1.1.1"), patch.object(market, "_PinnedHTTPS") as connection:
                    connection.return_value.sock = None
                    connection.return_value.getresponse.return_value = response
                    fetched = market._fetch_page(URL2, time.monotonic() + 1)
                    self.assertEqual(connection.return_value.request.call_args.kwargs["headers"]["Cache-Control"], "no-cache")
                    if accepted:
                        self.assertEqual(fetched, (URL2, body.decode("utf-8")))
                    else:
                        self.assertIsNone(fetched)
                    connection.return_value.close.assert_called_once()
                    self.assertTrue(response.closed)
                    self.assertTrue(response.isclosed())

    def test_connection_is_closed_even_if_response_cleanup_fails(self):
        with patch.object(market, "_public_address", return_value="1.1.1.1"), patch.object(market, "_PinnedHTTPS") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 403
            response.close.side_effect = OSError("cleanup failure")
            with self.assertRaises(OSError):
                market._fetch_page(URL2, time.monotonic() + 1)
            connection.return_value.close.assert_called_once()

    def test_challenge_and_oversized_responses_are_not_retried_or_parsed(self):
        class Response:
            def __init__(self, status, headers):
                self.status, self.headers = status, headers
            def getheader(self, name, default=None):
                return self.headers.get(name, default)
            def close(self):
                pass
            def read(self, size):
                raise AssertionError("Must not read unsupported response")
        responses = [Response(403, {}), Response(429, {}), Response(200, {"Content-Type": "text/html", "Content-Length": str(market.MAX_PAGE_BYTES + 1)}), Response(200, {"Content-Type": "application/json"})]
        for response in responses:
            with self.subTest(response=response), patch.object(market, "_public_address", return_value="1.1.1.1"), patch.object(market, "_PinnedHTTPS") as connection:
                connection.return_value.getresponse.return_value = response
                self.assertIsNone(market._fetch_page(URL2, time.monotonic() + 1))
                self.assertEqual(connection.call_count, 1)


if __name__ == "__main__":
    unittest.main()
