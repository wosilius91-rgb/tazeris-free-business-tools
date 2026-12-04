"""Original-page pricing, model matching and zero-spend network boundary tests."""

import copy
from datetime import datetime, timezone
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


class OriginalOfferTests(unittest.TestCase):
    def parse(self, data=None, *, identity=None, **options):
        return market.parse_product_page(URL1, page(data, **options), identity or IDENTITY, now=NOW)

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

    def test_active_offer_requires_eur_availability_condition_and_current_date(self):
        variations = [
            {"priceCurrency": "USD"}, {"availability": "https://schema.org/SoldOut"},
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

    def test_sold_page_marker_vetoes_stale_instock_jsonld(self):
        self.assertIsNone(self.parse(extra='<strong class="status">PARDUOTA</strong>'))
        self.assertIsNone(self.parse(product(title="Parduota President Teddy II CB radijo stotelė")))

    def test_ranges_conflicting_offers_and_conflicting_metadata_are_rejected(self):
        data = product()
        data["offers"] = {"@type": "AggregateOffer", "lowPrice": "50", "highPrice": "150", "priceCurrency": "EUR"}
        self.assertIsNone(self.parse(data))
        data["offers"] = [product("50")["offers"], product("150")["offers"]]
        self.assertIsNone(self.parse(data))
        self.assertIsNone(self.parse(extra='<meta property="product:price:amount" content="150">'))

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

    def test_no_per_metre_or_net_price_substitution(self):
        self.assertIsNone(self.parse(product(priceSpecification={"referenceQuantity": {"value": 1, "unitCode": "MTR"}})))
        self.assertIsNone(self.parse(product(priceSpecification={"valueAddedTaxIncluded": False})))
        self.assertEqual(self.parse(product(priceSpecification={"price": "120.00", "priceType": "https://schema.org/StrikethroughPrice"}))["price"], 80)


class EstimateTests(unittest.TestCase):
    def estimate_pages(self, pages, *, identity=None, hits=None):
        hits = hits if hits is not None else [{"href": url, "title": "Search result", "body": "99 €"} for url in pages]
        def fetch(url, deadline):
            return (url, pages[url]) if url in pages else None
        with patch.object(market, "_lookup", return_value=hits), patch.object(market, "_fetch_page", side_effect=fetch):
            return market.estimate(identity or IDENTITY)

    def test_two_original_used_offers_yield_median_and_eighty_percent(self):
        result = self.estimate_pages({URL1: page(product("80")), URL2: page(product("100"))})
        self.assertEqual(result["pricing_state"], "ready")
        self.assertEqual((result["market"], result["quick"]), (90, 72))
        self.assertEqual(len(result["sources"]), 2)
        self.assertTrue(all(source["verified"] for source in result["sources"]))
        self.assertFalse(any("admin_confirmed" in source for source in result["sources"]))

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

    def test_search_prices_alone_never_count_and_failed_pages_preserve_missing_state(self):
        hits = [{"href": URL1, "title": IDENTITY["name"] + " 20 €", "price": 20},
                {"href": URL2, "title": IDENTITY["name"] + " 30 €", "price": 30}]
        result = self.estimate_pages({}, hits=hits)
        self.assertIsNone(result["market"])
        self.assertIsNone(result["quick"])
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["pricing_state"], "needs_price")

    def test_canonical_duplicates_do_not_satisfy_two_comparables(self):
        duplicate = URL1.replace("president-teddy-ii-cb-radio", "tas-pats-president-teddy")
        result = self.estimate_pages({URL1: page(), duplicate: page(canonical=URL1)})
        self.assertIsNone(result["market"])
        self.assertEqual(len(result["sources"]), 1)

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
        self.assertTrue(all("President Teddy II" in query for query in queries))
        self.assertFalse(any("autodetal" in query or "naudota detalė" in query for query in queries))

    def test_wide_spread_remains_review_only(self):
        result = self.estimate_pages({URL1: page(product("20")), URL2: page(product("200"))})
        self.assertIsNone(result["market"])
        self.assertEqual(len(result["sources"]), 2)
        self.assertIn("skiriasi", result["notice"])


class SafeFetchTests(unittest.TestCase):
    def test_only_exact_allowlisted_https_product_hosts(self):
        bad = [
            "http://www.varle.lt/product", "https://varle.lt.evil.lt/product", "https://evil.varle.lt/product",
            "https://127.0.0.1/product", "https://[::1]/product", "https://varle.lt:444/product",
            "https://user:password@varle.lt/product", "https://www.varle.lt/search/?q=radio",
            "https://www.varle.lt/product?url=http://127.0.0.1/", "https://www.varle.lt/",
        ]
        for url in bad:
            with self.subTest(url=url), patch.object(socket, "getaddrinfo") as resolve:
                with self.assertRaises(ValueError):
                    market._fetch_page(url, time.monotonic() + 1)
                resolve.assert_not_called()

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
            def getheader(self, name, default=None):
                return "https://127.0.0.1/private" if name == "Location" else default
        with patch.object(market, "_public_address", return_value="1.1.1.1"), patch.object(market, "_PinnedHTTPS") as connection:
            connection.return_value.getresponse.return_value = Redirect()
            with self.assertRaises(ValueError):
                market._fetch_page(URL2, time.monotonic() + 1)
            self.assertEqual(connection.call_count, 1)
            connection.return_value.close.assert_called_once()

    def test_challenge_and_oversized_responses_are_not_retried_or_parsed(self):
        class Response:
            def __init__(self, status, headers):
                self.status, self.headers = status, headers
            def getheader(self, name, default=None):
                return self.headers.get(name, default)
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
