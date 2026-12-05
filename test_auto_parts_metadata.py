"""Share previews use the real public catalog policy, with isolated storage rows."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import http.client
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote
import xml.etree.ElementTree as ET

import auto_parts_metadata as metadata
import auto_parts_storage as store
import auto_parts_website as website


ORIGIN = "https://autovalta.example.lt"
KEY = "12345678-1234-4234-8234-123456789abc"
PHOTO = "/api/image/" + "a" * 64
TEMPLATE = b'''<!doctype html><html lang="lt"><head>
<meta charset="utf-8"><title>Old title</title>
<meta name="description" content="Old description">
<meta name="robots" content="noindex,nofollow,noarchive">
<meta property="og:title" content="Old social title">
<link rel="canonical" href="https://old.invalid/">
</head><body><main>Public application shell</main></body></html>'''


def item(**updates):
    result = {"id": KEY, "name": "Testinė automobilio lempa", "description": "Originali nuotrauka. Būklę aptarkite prieš pirkdami.",
              "quick": 79.50, "market": 987654.32, "cost_note": "PRIVATE_COST_SENTINEL", "sources": ["PRIVATE_SOURCE_SENTINEL"],
              "status": "available", "photo": PHOTO, "photos": [PHOTO], "kind": "part"}
    result.update(updates)
    return result


class Head(HTMLParser):
    def __init__(self, value):
        super().__init__(convert_charrefs=True)
        self.meta, self.canonical, self.titles, self.jsonld = {}, [], [], []
        self.title = self.script = False
        self.text = ""
        self.feed(value.decode("utf-8"))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = attrs.get("name", attrs.get("property"))
            self.meta.setdefault(key, []).append(attrs.get("content"))
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical.append(attrs.get("href"))
        if tag == "title":
            self.title, self.text = True, ""
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.script, self.text = True, ""

    def handle_endtag(self, tag):
        if tag == "title" and self.title:
            self.titles.append(self.text)
            self.title, self.text = False, ""
        if tag == "script" and self.script:
            self.jsonld.append(json.loads(self.text))
            self.script, self.text = False, ""

    def handle_data(self, value):
        if self.title or self.script:
            self.text += value


class PublicMetadataTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.settings = {"name": "AUTOVALTA", "phone": "+37061234567", "email": "",
                         "operator_name": "Testinis veiklos vykdytojas", "territory": "Testinė teritorija",
                         "transport_details": "", "services": {"buy": True, "transport": False, "parts": True}}
        self.context.enter_context(patch.dict(os.environ, {
            "AUTO_PARTS_WEBSITE_PUBLIC": "1", "AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN,
            "AUTO_PARTS_SESSION_SECRET": "synthetic-metadata-test-secret-0123456789"}))
        self.context.enter_context(patch.object(website.settings, "read", side_effect=lambda: self.settings))
        self.context.enter_context(patch.object(website, "_database_ready"))
        self.context.enter_context(patch.object(store, "initialize"))
        self.rows = self.context.enter_context(patch.object(store, "list_items", return_value=[item()]))
        # Metadata tests keep isolated storage fixtures while the catalog suite
        # exercises the new direct SQL lookup against real PostgreSQL.
        self.context.enter_context(patch.object(website, "catalog_item", side_effect=lambda key:
            next((entry for entry in website.catalog()["items"] if entry["id"] == key), None)))

    def render(self, query=None, path=metadata.PARTS_PATH):
        return metadata.render_public_page(TEMPLATE, path, "preke=" + KEY if query is None else query)

    def test_exact_product_title_photo_price_and_canonical_replace_generic_tags(self):
        status, body, indexable = self.render("preke=" + KEY.upper() + "&utm_source=PRIVATE_TRACKING")
        self.assertEqual(status, 200)
        self.assertTrue(indexable)
        head = Head(body)
        self.assertEqual(head.titles, ["Testinė automobilio lempa | AUTOVALTA"])
        self.assertEqual(head.canonical, [ORIGIN + metadata.PARTS_PATH + "?preke=" + KEY])
        self.assertEqual(head.meta["og:image"], [ORIGIN + PHOTO])
        self.assertEqual(head.meta["og:image:alt"], [item()["name"]])
        self.assertEqual(head.meta["og:url"], head.canonical)
        self.assertEqual(head.meta["twitter:card"], ["summary_large_image"])
        self.assertEqual(head.meta["robots"], ["index,follow"])
        self.assertIn("79,50 €", head.meta["description"][0])
        self.assertEqual(len(head.meta["description"]), 1)
        self.assertEqual(len(head.meta["og:title"]), 1)
        self.assertEqual(head.jsonld[0]["offers"]["price"], "79.50")
        self.assertEqual(head.jsonld[0]["offers"]["priceCurrency"], "EUR")
        self.assertEqual(head.jsonld[0]["offers"]["availability"], "https://schema.org/InStock")
        for value in (b"PRIVATE_COST", b"PRIVATE_SOURCE", b"PRIVATE_TRACKING", b"987654", b"Old title", b"old.invalid"):
            self.assertNotIn(value, body)
        self.assertNotIn("itemCondition", head.jsonld[0]["offers"])
        self.assertNotIn("aggregateRating", head.jsonld[0])

    def test_customer_text_cannot_escape_head_attribute_or_json_script(self):
        name = 'Lempa "><script>alert(1)</script> & žibintas'
        detail = '</script><img src=x onerror=alert(2)>\u2028</head> & \"tekstas\"'
        self.rows.return_value = [item(name=name, description=detail)]
        status, body, _ = self.render()
        self.assertEqual(status, 200)
        head = Head(body)
        self.assertEqual(head.meta["og:title"], [name + " | AUTOVALTA"])
        self.assertEqual(head.jsonld[0]["name"], name)
        self.assertEqual(head.jsonld[0]["description"], " ".join(detail.split()))
        self.assertEqual(body.count(b"<script"), 1)
        self.assertEqual(body.count(b"</head>"), 1)
        self.assertNotIn(b"<img", body)
        self.assertIn(b"\\u003c/script\\u003e", body)

    def test_private_site_and_disabled_parts_never_read_stock(self):
        for disabled in ("private", "parts"):
            with self.subTest(disabled=disabled):
                self.rows.reset_mock()
                if disabled == "private":
                    with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}):
                        status, body, indexable = self.render()
                    self.assertEqual(status, 401)
                else:
                    self.settings["services"]["parts"] = False
                    status, body, indexable = self.render()
                    self.assertEqual(status, 404)
                self.assertFalse(indexable)
                self.rows.assert_not_called()
                self.assertEqual(Head(body).jsonld, [])
                self.assertEqual(Head(body).meta["robots"], ["noindex,nofollow,noarchive"])
                self.assertNotIn(PHOTO.encode(), body)

    def test_real_catalog_filter_hides_drafts_hidden_and_expired_sold_rows(self):
        now = datetime.now(timezone.utc)
        for updates in ({"status": "draft"}, {"website_visible": False},
                        {"status": "sold", "sold_at": (now - timedelta(days=70)).isoformat()},
                        {"status": "sold", "sold_at": (now + timedelta(days=1)).isoformat()},
                        {"status": "sold", "sold_at": "invalid"}):
            with self.subTest(updates=updates):
                self.rows.return_value = [item(name="PRIVATE_HIDDEN_NAME", **updates)]
                status, body, indexable = self.render()
                self.assertEqual(status, 404)
                self.assertFalse(indexable)
                self.assertNotIn(b"PRIVATE_HIDDEN_NAME", body)
                self.assertNotIn(PHOTO.encode(), body)
                self.assertEqual(Head(body).jsonld, [])

    def test_recently_sold_item_is_marked_sold_not_offered_as_in_stock(self):
        self.rows.return_value = [item(status="sold", sold_at=datetime.now(timezone.utc).isoformat())]
        status, body, _ = self.render()
        self.assertEqual(status, 200)
        head = Head(body)
        self.assertTrue(head.titles[0].startswith("Parduota:"))
        self.assertTrue(head.meta["description"][0].startswith("Parduota."))
        self.assertEqual(head.jsonld[0]["offers"]["availability"], "https://schema.org/SoldOut")
        self.assertNotIn(KEY.encode(), metadata.sitemap()[1])

    def test_untrusted_photo_and_invalid_price_never_produce_false_offer(self):
        for price in (None, True, 0, -1, "NaN", "1000001"):
            with self.subTest(price=price):
                self.rows.return_value = [item(quick=price, photo="https://external.invalid/private", photos=["https://external.invalid/private"])]
                status, body, _ = self.render()
                self.assertEqual(status, 200)
                head = Head(body)
                self.assertNotIn("offers", head.jsonld[0])
                self.assertNotIn("image", head.jsonld[0])
                self.assertEqual(head.meta["og:image"], [ORIGIN + "/autovalta-logo.png"])
                self.assertEqual(head.meta["twitter:card"], ["summary"])
                self.assertNotIn(b"external.invalid", body)

    def test_invalid_or_ambiguous_product_query_is_unindexable_not_catalog_success(self):
        for query in ("preke=", "preke=not-a-uuid", "preke=" + KEY + "&preke=" + KEY,
                      "preke=" + quote('<script>alert(1)</script>'), "preke=" + "x" * 8300,
                      "&".join("a" + str(n) + "=1" for n in range(41)),
                      "preke=00000000-0000-4000-8000-000000000000"):
            with self.subTest(query=query[:100]):
                status, body, indexable = self.render(query)
                self.assertEqual(status, 404)
                self.assertFalse(indexable)
                self.assertEqual(Head(body).jsonld, [])

    def test_generic_page_metadata_and_inactive_service_are_truthful(self):
        status, body, indexable = self.render("utm_source=ignored", "/svetaine")
        self.assertEqual(status, 200)
        self.assertTrue(indexable)
        self.assertEqual(Head(body).canonical, [ORIGIN + "/"])
        self.assertEqual(Head(body).jsonld, [])
        status, body, indexable = self.render("", "/svetaine/transportavimas")
        self.assertEqual(status, 200)
        self.assertFalse(indexable)
        self.assertIn("neaktyvi", Head(body).meta["description"][0])
        self.rows.assert_not_called()

    def test_backend_failure_does_not_publish_stale_item_or_false_sitemap(self):
        self.rows.side_effect = RuntimeError("PRIVATE_DATABASE_DETAIL")
        with self.assertLogs(level="WARNING") as logs:
            status, body, indexable = self.render()
            sitemap_status, sitemap = metadata.sitemap()
        self.assertEqual(status, 503)
        self.assertEqual(sitemap_status, 503)
        self.assertFalse(indexable)
        self.assertEqual(Head(body).jsonld, [])
        self.assertNotIn("PRIVATE_DATABASE_DETAIL", str(logs.output))
        self.assertNotIn(b"PRIVATE_DATABASE_DETAIL", body + sitemap)

    def test_sitemap_includes_unique_available_products_and_active_pages_with_bound(self):
        now = datetime.now(timezone.utc)
        self.rows.return_value = [item(), item(),
            item(id="22222222-2222-4222-8222-222222222222", status="sold", sold_at=now.isoformat()),
            item(id="33333333-3333-4333-8333-333333333333", website_visible=False),
            item(id="44444444-4444-4444-8444-444444444444", status="draft")]
        status, xml = metadata.sitemap()
        self.assertEqual(status, 200)
        root = ET.fromstring(xml)
        urls = [node.text for node in root.findall("{*}url/{*}loc")]
        self.assertEqual(urls.count(ORIGIN + metadata.PARTS_PATH + "?preke=" + KEY), 1)
        self.assertNotIn(ORIGIN + "/svetaine/transportavimas", urls)
        self.assertEqual(len(urls), 6)
        self.assertNotIn(b"PRIVATE_", xml)
        with patch.object(metadata, "MAX_SITEMAP_URLS", 6):
            self.rows.return_value += [item(id="55555555-5555-4555-8555-555555555555")]
            self.assertEqual(len(ET.fromstring(metadata.sitemap()[1]).findall("{*}url")), 6)
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}):
            self.assertEqual(metadata.sitemap(), (404, b"Not found"))

    def test_robots_allow_public_image_fetch_without_opening_other_api(self):
        robots = metadata.robots()
        self.assertIn("Disallow: /api/\n", robots)
        self.assertIn("Allow: /api/image/\n", robots)
        self.assertIn("Disallow: /valdymas\n", robots)
        self.assertIn("Sitemap: " + ORIGIN + "/sitemap.xml", robots)
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}):
            self.assertEqual(metadata.robots(), "User-agent: *\nDisallow: /\n")

    def test_real_template_head_preserves_application_body(self):
        template = Path(__file__).with_name("auto_parts_preview.html").read_bytes()
        status, body, _ = metadata.render_public_page(template, metadata.PARTS_PATH, "preke=" + KEY)
        self.assertEqual(status, 200)
        self.assertEqual(body.split(b"</head>", 1)[1], template.split(b"</head>", 1)[1])
        self.assertEqual(len(Head(body).titles), 1)
        self.assertEqual(len(Head(body).jsonld), 1)

    def test_real_http_routes_render_cards_sitemap_and_private_gates(self):
        from http.server import ThreadingHTTPServer
        from auto_parts_server import Handler
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def request(path):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request("GET", path, headers={"Host": "untrusted.invalid"})
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()
        try:
            status, headers, body = request(metadata.PARTS_PATH + "?preke=" + KEY)
            self.assertEqual(status, 200)
            self.assertEqual(headers["X-Robots-Tag"], "index, follow")
            self.assertEqual(Head(body).meta["og:image"], [ORIGIN + PHOTO])
            self.assertEqual(Head(body).canonical, [ORIGIN + metadata.PARTS_PATH + "?preke=" + KEY])
            self.assertNotIn(b"untrusted.invalid", body)
            status, headers, body = request(metadata.PARTS_PATH + "?preke=00000000-0000-4000-8000-000000000000")
            self.assertEqual(status, 404)
            self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow, noarchive")
            self.assertEqual(Head(body).jsonld, [])
            status, headers, body = request("/sitemap.xml")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "application/xml; charset=utf-8")
            self.assertIn(("?preke=" + KEY).encode(), body)
            self.assertIn(b"Allow: /api/image/\n", request("/robots.txt")[2])
            with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}):
                status, headers, body = request(metadata.PARTS_PATH + "?preke=" + KEY)
                self.assertEqual(status, 401)
                self.assertEqual(headers["X-Robots-Tag"], "noindex, nofollow, noarchive")
                self.assertEqual(Head(body).jsonld, [])
                self.assertNotIn(PHOTO.encode(), body)
                self.assertEqual(request("/sitemap.xml")[0], 404)
                self.assertEqual(request("/robots.txt")[2], b"User-agent: *\nDisallow: /\n")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
