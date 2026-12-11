"""Paginated public catalog verified with 500 synthetic items in local PostgreSQL."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import http.server
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlparse
import uuid

import auto_parts_catalog as catalog
import auto_parts_metadata as metadata
import auto_parts_storage as store
import auto_parts_website as website


ORIGIN = "https://autovalta.example.lt"
PHOTO = "/api/image/" + "a" * 64


def key(number):
    return str(uuid.UUID(int=number))


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class CatalogPostgresTests(unittest.TestCase):
    def setUp(self):
        from psycopg import sql
        self.url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(self.url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
            raise RuntimeError("Refusing non-local test database")
        self.base = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url,
            "AUTO_PARTS_SESSION_SECRET": "synthetic-catalog-secret-01234567890123456789",
            "AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN, "AUTO_PARTS_WEBSITE_PUBLIC": "1"})
        self.base.start()
        self.schema = "catalog_fixture_" + uuid.uuid4().hex
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.scope = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url + ("&" if "?" in self.url else "?") + "options=-csearch_path%3D" + self.schema})
        self.scope.start()
        self.now = datetime.now(timezone.utc)
        self.rows = {}
        self.business = {"name": "AUTOVALTA", "phone": "+37061234567", "operator_name": "Testinis vykdytojas",
                         "territory": "Testinė teritorija", "services": {"buy": True, "transport": False, "parts": True}}
        self.settings = patch.object(website.settings, "read", side_effect=lambda: self.business)
        self.settings.start()
        store.initialize()
        records = []
        for number in range(1, 501):
            payload = self.payload(number)
            if number == 500:
                payload.update(name="ŽIBINTAS už 50% A_B", description="Sutampanti paskutinio puslapio detalė. " + "Aprašymas. " * 55)
            if number == 499:
                payload.update(name="ŽARNA KLAIPĖDA", description="Galutinė naudotos detalės informacija.")
            self.rows[key(number)] = payload
            records.append((key(number), json.dumps(payload, ensure_ascii=False), self.now - timedelta(seconds=number)))
        extras = {
            501: {"website_visible": False, "name": "PRIVATE_HIDDEN_NAME"},
            502: {"status": "draft", "name": "PRIVATE_DRAFT_NAME"},
            503: {"status": "sold", "sold_at": (self.now - timedelta(days=3)).isoformat()},
            504: {"status": "sold", "sold_at": (self.now - timedelta(days=30) + timedelta(minutes=1)).isoformat()},
            505: {"status": "sold", "sold_at": (self.now - timedelta(days=30) - timedelta(seconds=1)).isoformat()},
            506: {"status": "sold", "sold_at": (self.now + timedelta(days=1)).isoformat()},
            507: {"status": "sold", "sold_at": "not a date"},
            508: {"status": "sold", "sold_at": "2026-99-99T12:00:00+00:00"},
            509: {"status": "sold", "sold_at": (self.now - timedelta(days=2)).astimezone(timezone(timedelta(hours=3))).isoformat()},
            510: {"website_visible": "false"},
            511: {"quick": None}, 512: {"quick": "12.00"}, 513: {"quick": True},
            514: {"name": " "}, 515: {"name": None}, 516: {"quick": 0},
        }
        for number, updates in extras.items():
            payload = self.payload(number, **updates)
            self.rows[key(number)] = payload
            records.append((key(number), json.dumps(payload, ensure_ascii=False), self.now - timedelta(seconds=number)))
        self.visible = {key(number) for number in range(1, 501)} | {key(number) for number in (503, 504, 509, 510)}
        with store.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO auto_parts_inventory(id,payload,created_at) VALUES (%s,%s::jsonb,%s)", records)

    def tearDown(self):
        from psycopg import sql
        self.settings.stop()
        self.scope.stop()
        try:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.base.stop()

    @staticmethod
    def payload(number, **updates):
        value = {"name": "Prekė " + str(number).zfill(4), "description": "Sintetinė prekė bandymui. " + "Aprašymas. " * 55,
                 "quick": ((number * 37) % 500) + 1.25, "kind": "car" if number % 5 == 0 else "part",
                 "status": "available", "photo": PHOTO, "photos": [PHOTO],
                 "purchase_cost_cents": 87654321, "market": 987654.32, "cost_note": "PRIVATE_COST_SENTINEL",
                 "sources": [{"url": "https://private-source.invalid/secret"}], "private_notes": "PRIVATE_NOTES_SENTINEL"}
        if value["kind"] == "car":
            value.update(asking_price=value["quick"] + 200, sdk="TESTCODE", sdk_reviewed=True)
        value.update(updates)
        return value

    def insert(self, number, *, created=None, **updates):
        with store.connection() as conn:
            conn.execute("INSERT INTO auto_parts_inventory(id,payload,created_at) VALUES (%s,%s::jsonb,%s)",
                         (key(number), json.dumps(self.payload(number, **updates)), created or catalog._now()))

    def all_pages(self, **filters):
        values, pages, cursor = [], [], None
        while True:
            query = dict(filters)
            if cursor:
                query["cursor"] = cursor
            page = catalog.page(urlencode(query))
            pages.append(page)
            self.assertLessEqual(len(page["items"]), 24)
            values.extend(page["items"])
            self.assertEqual(page["has_more"], page["next_cursor"] is not None)
            if not page["has_more"]:
                return values, pages
            self.assertNotEqual(cursor, page["next_cursor"])
            self.assertLess(len(pages), 50)
            cursor = page["next_cursor"]

    @contextmanager
    def http(self, real_login=False):
        import auto_parts_api as api
        import auto_parts_auth as auth
        from auto_parts_server import Handler
        token = ''
        if not real_login:
            token = auth.issue_session()
            api.register_session(token)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def call(path, owner=False, data=None):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                headers = {"Cookie": "auto_parts_session=" + token} if owner else {}
                if data is not None:
                    headers.update({"Origin": ORIGIN, "Content-Type": "application/json"})
                client.request("POST" if data is not None else "GET", path,
                               body=json.dumps(data) if data is not None else None, headers=headers)
                response = client.getresponse()
                return response.status, response.read(), dict(response.getheaders())
            finally:
                client.close()
        try:
            if real_login:
                import hashlib
                from http.cookies import SimpleCookie
                password = "isolated-catalog-test-only"
                salt = bytes.fromhex("abcdef0123456789abcdef0123456789")
                digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
                with patch.dict(os.environ, {"AUTO_PARTS_PASSWORD_HASH": f"{salt.hex()}:600000:{digest.hex()}"}):
                    status, raw, headers = call("/api/login", data={"password": password})
                self.assertEqual(status, 200, raw)
                token = SimpleCookie(headers["Set-Cookie"])["auto_parts_session"].value
                self.assertTrue(json.loads(call("/api/session", owner=True)[1])["admin"])
            yield call
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_every_visible_item_has_one_stable_page_and_private_fields_never_leave_db_projection(self):
        with patch.object(store, "list_items", side_effect=AssertionError("Public paging must not load full private inventory")):
            values, pages = self.all_pages()
        ids = [value["id"] for value in values]
        self.assertEqual(set(ids), self.visible)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(pages), 21)
        self.assertTrue(all(page["total"] == 504 for page in pages))
        self.assertEqual([value["id"] for value in pages[0]["items"]], [key(number) for number in range(1, 25)])
        self.assertEqual(pages[0]["featured"]["id"], key(5))
        self.assertNotIn("featured", pages[1])
        serialized = json.dumps(values)
        for secret in ("PRIVATE_", "private-source.invalid", "purchase_cost_cents", "website_visible", "987654", "87654321"):
            self.assertNotIn(secret, serialized)

    def test_global_price_sort_and_category_filter_are_not_first_page_only(self):
        for sort, reverse in (("low", False), ("high", True)):
            values, pages = self.all_pages(sort=sort, kind="car")
            expected = {key for key in self.visible if self.rows[key]["kind"] == "car"}
            self.assertEqual({value["id"] for value in values}, expected)
            self.assertEqual([value["asking_price"] for value in values], sorted([self.rows[key]["asking_price"] for key in expected], reverse=reverse))
            self.assertTrue(all(page["total"] == len(expected) for page in pages))
            self.assertNotIn("featured", pages[0])

    def test_car_offer_uses_reviewed_asking_and_sdk_and_never_uses_quick_price(self):
        self.insert(801, name="Pasiūlymas be kodo", kind="car", quick=550, asking_price=700)
        self.insert(802, name="Pasiūlymas su kodu", kind="car", quick=550, asking_price=700,
                    sdk="TESTCODE", sdk_reviewed=True)
        self.insert(803, name="Pasiūlymas pigesnis", kind="car", quick=600, asking_price=650,
                    sdk="TESTCODE", sdk_reviewed=True)
        page = catalog.page("q=Pasi%C5%ABlymas&kind=car&sort=low")
        self.assertEqual([x["id"] for x in page["items"]], [key(803), key(802)])
        self.assertIsNone(catalog.detail(key(801)))
        for row in (page["items"][1], catalog.detail(key(802))):
            self.assertEqual((row["asking_price"], row["sdk"]), (700, "TESTCODE"))
            self.assertNotIn("quick", row)
            self.assertNotIn("sdk_reviewed", row)

    def test_owner_login_reviewed_offer_private_catalog_sort_and_sale(self):
        car = key(811)
        other = key(812)
        self.insert(811, name="SDK eigos automobilis", kind="car", market=800, quick=550,
                    description="Važiuojantis.\nSDK: OLDOWNER", sdk="OLDOWNER")
        self.insert(812, name="SDK eigos palyginimas", kind="car", quick=750,
                    asking_price=650, sdk="TESTCODE", sdk_reviewed=True)
        from auto_parts_api import load_item
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}), self.http(real_login=True) as call:
            route = "/api/items/" + car + "/car-offer"
            detail = "/api/website/items/" + car
            listing = "/api/website/items?q=SDK+eigos&kind=car&sort=low"
            revision = load_item(car)["revision"]
            offer = {"revision": revision, "asking_price": 700, "sdk": "TESTCODE", "confirm": True}
            self.assertEqual(call(route, data=offer)[0], 401)
            self.assertEqual(call(detail)[0], 401)
            self.assertEqual(call(detail, owner=True)[0], 404)
            self.assertEqual(call(route, owner=True, data={**offer, "confirm": False})[0], 400)
            status, raw, _ = call(route, owner=True, data=offer)
            self.assertEqual(status, 200, raw)
            saved = json.loads(raw)
            self.assertFalse(saved["published"])
            self.assertEqual(call(route, owner=True, data=offer)[0], 409)
            self.assertEqual(load_item(car)["quick"], 550)
            status, raw, _ = call(listing, owner=True)
            self.assertEqual(status, 200, raw)
            rows = json.loads(raw)["items"]
            self.assertEqual([x["id"] for x in rows], [other, car])
            item = json.loads(call(detail, owner=True)[1])["item"]
            self.assertEqual((item["asking_price"], item["sdk"]), (700, "TESTCODE"))
            self.assertNotIn("quick", item)
            self.assertNotIn("OLDOWNER", item["description"])
            self.assertNotIn("sdk_reviewed", item)
            self.assertEqual(call(detail)[0], 401)
            status, raw, _ = call("/api/items/" + car + "/sell", owner=True,
                                  data={"revision": saved["revision"], "actual_price": 680})
            self.assertEqual(status, 200, raw)
            sold = load_item(car)
            self.assertEqual((sold["status"], sold["actual_price_cents"], sold["quick"]), ("sold", 68000, 550))
            self.assertEqual(call(route, owner=True, data={**offer, "revision": sold["revision"]})[0], 409)
            item = json.loads(call(detail, owner=True)[1])["item"]
            self.assertEqual(item["status"], "sold")
            self.assertNotIn("actual_price_cents", item)
            self.assertEqual(call(detail)[0], 401)

    def test_unicode_normalized_literal_search_finds_last_page_item(self):
        for query in ("  žibintas  ", "ŽIBINTAS", "z\u030cibintas", "50%", "A_B"):
            with self.subTest(query=query):
                page = catalog.page(urlencode({"q": query}))
                self.assertEqual(page["total"], 1)
                self.assertEqual(page["items"][0]["id"], key(500))
                self.assertFalse(page["has_more"])
        self.assertEqual(catalog.page(urlencode({"q": "klaipėda"}))["items"][0]["id"], key(499))
        for query in ("PRIVATE_COST_SENTINEL", "PRIVATE_HIDDEN_NAME", "PRIVATE_DRAFT_NAME", "' OR 1=1 --", "A%B"):
            self.assertEqual(catalog.page(urlencode({"q": query}))["total"], 0)

    def test_cursor_signature_filter_binding_expiry_and_query_bounds(self):
        page = catalog.page()
        cursor = page["next_cursor"]
        encoded, signed = cursor.split(".")
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        # Flip a meaningful signature bit; never accidentally keep the original.
        changed = alphabet[alphabet.index(signed[0]) ^ 1] + signed[1:]
        # SHA-256 signatures have two unused bits in the last base64 character.
        alias = signed[:-1] + alphabet[alphabet.index(signed[-1]) ^ 1]
        for query in ("limit=500", "kind=truck", "sort=cost", "q=a&q=b", "cursor=not-valid",
                      urlencode({"q": "x" * 201}), urlencode({"q": "nul\0text"}),
                      urlencode({"cursor": encoded + "." + changed}),
                      urlencode({"cursor": encoded + "." + alias}),
                      urlencode({"cursor": cursor, "q": "Prekė"}),
                      urlencode({"cursor": cursor, "kind": "car"}),
                      urlencode({"cursor": cursor, "sort": "high"})):
            with self.subTest(query=query[:70]), self.assertRaises(catalog.CatalogQueryError):
                catalog.page(query)
        with patch.object(catalog, "_now", return_value=self.now + timedelta(seconds=catalog.CURSOR_TTL + 5)):
            with self.assertRaises(catalog.CatalogQueryError):
                catalog.page(urlencode({"cursor": cursor}))
        self.assertEqual(catalog.page("q=" + "x" * 200)["total"], 0)

    def test_new_insert_does_not_shift_existing_cursor_or_duplicate_rows(self):
        first = catalog.page()
        snapshot_before_insert = catalog._now()
        self.insert(900, created=snapshot_before_insert + timedelta(seconds=1))
        with patch.object(catalog, "_now", return_value=snapshot_before_insert + timedelta(seconds=2)):
            second = catalog.page(urlencode({"cursor": first["next_cursor"]}))
            fresh = catalog.page()
        first_ids = {row["id"] for row in first["items"]}
        self.assertFalse(first_ids & {row["id"] for row in second["items"]})
        self.assertNotIn(key(900), {row["id"] for row in second["items"]})
        self.assertEqual(second["total"], 504)
        self.assertEqual(fresh["items"][0]["id"], key(900))
        self.assertEqual(fresh["total"], 505)

    def test_unseen_price_change_returns_http_refresh_instead_of_skipping_item(self):
        with self.http() as call:
            status, raw, _ = call("/api/website/items?sort=low")
            self.assertEqual(status, 200)
            first = json.loads(raw)
            self.assertNotIn(key(301), {value["id"] for value in first["items"]})
            with store.connection() as conn:
                conn.execute("UPDATE auto_parts_inventory SET payload=payload || '{\"quick\":0.01}'::jsonb WHERE id=%s", (key(301),))
            status, raw, _ = call("/api/website/items?" + urlencode({"sort": "low", "cursor": first["next_cursor"]}))
            self.assertEqual(status, 400)
            self.assertIn("Atnaujinkite katalogą", json.loads(raw)["error"])
            status, raw, _ = call("/api/website/items?sort=low")
            self.assertEqual(status, 200)
            fresh = json.loads(raw)
            self.assertEqual(fresh["items"][0]["id"], key(301))
            self.assertEqual(fresh["total"], 504)

    def test_delete_hide_and_filter_membership_edits_invalidate_all_sort_cursors(self):
        for sort in ("default", "low", "high"):
            for mutation in ("delete", "hide", "name", "kind"):
                with self.subTest(sort=sort, mutation=mutation):
                    query = {"sort": sort, "kind": "car"} if mutation == "kind" else {"sort": sort, "q": "Prekė"}
                    first = catalog.page(urlencode(query))
                    self.assertTrue(first["has_more"])
                    try:
                        with store.connection() as conn:
                            if mutation == "delete":
                                conn.execute("DELETE FROM auto_parts_inventory WHERE id=%s", (key(450),))
                            else:
                                update = {"website_visible": False} if mutation == "hide" else {"name": "Neatitinkantis filtras", "description": "Kitas aprašymas"} if mutation == "name" else {"kind": "part"}
                                conn.execute("UPDATE auto_parts_inventory SET payload=payload || %s::jsonb WHERE id=%s", (json.dumps(update), key(450)))
                        with self.assertRaisesRegex(catalog.CatalogQueryError, "Katalogas pasikeitė"):
                            catalog.page(urlencode({**query, "cursor": first["next_cursor"]}))
                    finally:
                        with store.connection() as conn:
                            conn.execute("INSERT INTO auto_parts_inventory(id,payload,created_at) VALUES (%s,%s::jsonb,%s) "
                                         "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,created_at=excluded.created_at",
                                         (key(450), json.dumps(self.rows[key(450)]), self.now - timedelta(seconds=450)))

    def test_equal_date_and_price_ties_use_uuid_for_stable_cursors(self):
        tied_date = self.now - timedelta(milliseconds=1)
        for number in range(1000, 1030):
            self.insert(number, created=tied_date, name="Vienoda prekė", quick=15.25,
                        **({"asking_price": 15.25} if number % 5 == 0 else {}))
        first = catalog.page("q=Vienoda&sort=low")
        second = catalog.page(urlencode({"q": "vienoda", "sort": "low", "cursor": first["next_cursor"]}))
        actual = [row["id"] for row in first["items"] + second["items"]]
        self.assertEqual(actual, [key(number) for number in reversed(range(1000, 1030))])
        self.assertEqual(second["total"], 30)
        self.assertFalse(second["has_more"])

    def test_projection_rechecks_owner_hide_after_metadata_scan(self):
        # The available car at key(5) is the home feature at scan time.
        public_rows = catalog._public_rows
        def hide_then_read(conn, keys):
            conn.execute("UPDATE auto_parts_inventory SET payload=payload || '{\"website_visible\":false}'::jsonb WHERE id=%s", (key(5),))
            return public_rows(conn, keys)
        with patch.object(catalog, "_public_rows", side_effect=hide_then_read):
            page = catalog.page()
        self.assertNotIn(key(5), {row["id"] for row in page["items"]})
        self.assertEqual(page["total"], 503)
        self.assertIsNone(page["featured"])
        with self.assertRaisesRegex(catalog.CatalogQueryError, "Katalogas pasikeitė"):
            catalog.page(urlencode({"cursor": page["next_cursor"]}))
        refreshed = catalog.page()
        self.assertEqual(refreshed["total"], 503)
        self.assertNotIn(key(5), {row["id"] for row in refreshed["items"]})

    def test_home_car_priority_falls_back_to_available_parts(self):
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_inventory SET payload=payload || %s::jsonb WHERE payload->>'kind'='car'",
                         (json.dumps({"website_visible": False}),))
        page = catalog.page()
        self.assertEqual(page["featured"]["id"], key(1))
        self.assertEqual(page["featured"]["kind"], "part")

    def test_home_featured_can_be_beyond_first_sold_page(self):
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_inventory SET payload=payload || %s::jsonb WHERE id=ANY(%s::uuid[])",
                         (json.dumps({"status": "sold", "sold_at": self.now.isoformat()}), [key(n) for n in range(1, 31)]))
        with patch.object(catalog, "_public_rows", wraps=catalog._public_rows) as read:
            page = catalog.page()
        self.assertTrue(all(value["status"] == "sold" for value in page["items"]))
        self.assertEqual(page["featured"]["id"], key(35))
        self.assertEqual(page["featured"]["status"], "available")
        self.assertLessEqual(len(read.call_args.args[1]), 26)

    def test_direct_item_and_server_metadata_do_not_load_first_or_full_catalog(self):
        template = Path(__file__).with_name("auto_parts_preview.html").read_bytes()
        with patch.object(store, "list_items", side_effect=AssertionError("No full catalog for deep link")), \
             patch.object(website, "catalog_page", side_effect=AssertionError("No first page for deep link")):
            value = website.catalog_item(key(500), require_renderable=True)
            status, body, indexable = metadata.render_public_page(template, metadata.PARTS_PATH, "preke=" + key(500))
        self.assertEqual(value["id"], key(500))
        self.assertEqual(status, 200)
        self.assertTrue(indexable)
        self.assertIn("ŽIBINTAS už 50% A_B".encode(), body)
        self.assertIn(("?preke=" + key(500)).encode(), body)
        self.assertNotIn(b"PRIVATE_", body)
        for number in (501, 502, 505, 506, 507, 508, 511, 512, 513, 514, 515, 516, 99999):
            self.assertIsNone(website.catalog_item(key(number), require_renderable=True))
        self.assertIsNone(website.catalog_item("invalid"))

    def test_http_page_detail_private_gates_disabled_service_and_bad_query(self):
        with self.http() as call:
            status, raw, _ = call("/api/website/items")
            first = json.loads(raw)
            self.assertEqual(status, 200)
            self.assertEqual(len(first["items"]), 24)
            self.assertEqual(first["total"], 504)
            self.assertEqual(call("/api/website/items?cursor=invalid")[0], 400)
            status, raw, _ = call("/api/website/items/" + key(500))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["item"]["id"], key(500))
            self.assertEqual(call("/api/website/items/" + key(501))[0], 404)
            self.assertEqual(call("/api/website/items/" + key(511))[0], 404)
            self.assertEqual(call("/api/website/items/invalid")[0], 404)
            self.business["services"]["parts"] = False
            self.assertEqual(json.loads(call("/api/website/items")[1])["total"], 0)
            self.assertEqual(call("/api/website/items/" + key(500))[0], 404)
            with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}):
                self.assertEqual(call("/api/website/items")[0], 401)
                self.assertEqual(call("/api/website/items/" + key(500))[0], 401)
                self.assertEqual(call("/api/website/items", owner=True)[0], 200)
                self.assertEqual(call("/api/website/items/" + key(500), owner=True)[0], 200)

    def test_exact_thirty_day_boundary_and_malformed_date_safe(self):
        fixed_now = datetime(2026, 3, 31, 12, 0, tzinfo=timezone.utc)
        cases = {2001: "2026-03-01T12:00:00+00:00", 2002: "2026-03-01T11:59:59+00:00",
                 2003: "2026-03-01T14:00:01+02:00", 2004: "2026-03-31T12:00:01+00:00",
                 2005: "2026-02-30T12:00:00Z", 2006: "2026-03-01T12:00:00", 2007: [],
                 2008: "2026-02-28T12:00:00+00:00"}
        for number, sold_at in cases.items():
            self.insert(number, created=fixed_now - timedelta(days=40), name="Riba " + str(number), status="sold", sold_at=sold_at)
        with patch.object(catalog, "_now", return_value=fixed_now):
            page = catalog.page("q=Riba")
            self.assertEqual({row["id"] for row in page["items"]}, {key(2001), key(2003)})
            self.assertEqual(page["total"], 2)

    def test_customer_transfer_reduction_for_five_hundred_item_fixture(self):
        before = json.dumps(website.catalog(), ensure_ascii=False, separators=(",", ":")).encode()
        after = json.dumps(catalog.page(), ensure_ascii=False, separators=(",", ":")).encode()
        self.assertLess(len(after), len(before) * .08)
        print("Synthetic 500-item catalog payload: full=" + str(len(before)) +
              " bytes; first24+featured=" + str(len(after)) + " bytes; reduction=" +
              format((1 - len(after) / len(before)) * 100, ".1f") + "%", flush=True)


if __name__ == "__main__":
    unittest.main()
