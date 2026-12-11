"""Disconnected radar rules and owner HTTP contracts on disposable PostgreSQL.

No Facebook connection, external page, push delivery or production record is
used. Database tests refuse non-local or non-test databases explicitly.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import http.server
import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlparse
import uuid

import auto_parts_radar as radar
import auto_parts_storage as store


ORIGIN = "https://autovalta.example.lt"
SECRET = "synthetic-radar-test-secret-not-production-0123456789"
GROUP_URL = "https://www.facebook.com/groups/123456/"


def listing(number=1, **overrides):
    return {"url": GROUP_URL + "posts/" + str(number) + "/", "title": "CB racija",
            "text": "Naudota, tvarkinga", "currency": "EUR", "price": 50,
            "location": "Šiauliai", "published_at": "2026-01-02T10:00:00+02:00", **overrides}


def reviewed_costs(expenses):
    return {"cost_breakdown": {"repair": expenses, "collection": 0, "preparation": 0,
                               "transaction": 0, "reserve": 0},
            "comparable_urls": [], "review_confirmed": True}


@contextmanager
def http_server(token=""):
    from auto_parts_server import Handler
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    with patch.object(Handler, "log_message", return_value=None):
        thread.start()
        def call(path, data=None, *, authorized=True, origin=ORIGIN, method=None, raw=None):
            method = method or ("POST" if data is not None or raw is not None else "GET")
            headers = {"Cookie": "auto_parts_session=" + token} if authorized and token else {}
            if method == "POST":
                headers["Content-Type"] = "application/json"
                if origin is not None:
                    headers["Origin"] = origin
            encoded = json.dumps(data, ensure_ascii=False) if raw is None else raw
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                client.request(method, path, body=encoded.encode() if method == "POST" else None, headers=headers)
                response = client.getresponse()
                return response.status, json.loads(response.read()), dict(response.getheaders())
            finally:
                client.close()
        try:
            yield call
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


class RadarRulesTests(unittest.TestCase):
    def test_phone_phrases_normalize_without_changing_labels_and_exclusions_win(self):
        settings = radar.validate_settings({**radar.default_settings(), "include": ["  RACIJA  ", "racija", "Žibintas"],
                                            "exclude": ["REMONTUI"], "locations": ["Siauliai", "Klaipeda"]})
        self.assertEqual(settings["include"], ["RACIJA", "Žibintas"])
        self.assertTrue(radar.matches(settings, radar._listing(listing(title="ŽIBINTAS", location="Klaipėda"))))
        self.assertTrue(radar.matches(settings, radar._listing(listing(location="ŠIAULIAI"))))
        self.assertFalse(radar.matches(settings, radar._listing(listing(text="Tik remontui"))))
        self.assertFalse(radar.matches(settings, radar._listing(listing(title="Durys"))))
        self.assertEqual(radar.normalize("  ĄČĘĖ ĮŠŲŪŽ \tA4\n "), "acee isuuz a4")
        literal = {**radar.default_settings(), "include": ["100%_"]}
        self.assertFalse(radar.matches(literal, radar._listing(listing(title="100ABC"))))
        self.assertTrue(radar.matches(literal, radar._listing(listing(title="100%_ pažymėta"))))

    def test_prices_and_unknown_fields_follow_explicit_policies_without_inference(self):
        settings = {**radar.default_settings(), "min_price": 40, "max_price": 60,
                    "locations": ["Siauliai"], "unknown_price": "exclude", "unknown_location": "exclude"}
        for price, location, expected in ((40, "Šiauliai", True), (60, "Šiauliai", True), (39.99, "Šiauliai", False),
                                          (60.01, "Šiauliai", False), (None, "Šiauliai", False), (50, "", False), (50, "Vilnius", False)):
            with self.subTest(price=price, location=location):
                self.assertIs(radar.matches(settings, radar._listing(listing(price=price, location=location))), expected)
        unknown = radar._listing(listing(price=None, location="", text="Kaina 50 EUR, Šiauliai"))
        self.assertIsNone(unknown["price"])
        self.assertEqual(unknown["location"], "")
        self.assertFalse(radar.matches(settings, unknown))
        self.assertTrue(radar.matches({**settings, "unknown_price": "include", "unknown_location": "include"}, unknown))
        self.assertEqual(radar._listing(listing(price=0))["price"], 0)
        for bad in (-1, 0.001, 1000000.01, True, "50", float("nan"), float("inf")):
            with self.subTest(bad=str(bad)), self.assertRaises(radar.RadarError):
                radar._listing(listing(price=bad))

    def test_group_and_original_post_urls_canonicalize_without_network_or_redirects(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("No external requests")) as network:
            self.assertEqual(radar.group_url("https://m.facebook.com/groups/00123456/?mibextid=discard#fragment"), GROUP_URL)
            self.assertEqual(radar.group_url("https://facebook.com/groups/LT.Autodalys"), "https://www.facebook.com/groups/lt.autodalys/")
            self.assertEqual(radar.post_url("https://mbasic.facebook.com/groups/123456/permalink/0001/?ref=share"), GROUP_URL + "posts/1/")
            for value in ("http://www.facebook.com/groups/123456/", "https://www.facebook.com.evil.invalid/groups/123456/",
                          "https://www.facebook.com:443/groups/123456/", "https://user@www.facebook.com/groups/123456/",
                          "https://www.facebook.com/share/g/example/", "https://fb.com/groups/123456/",
                          "https://www.facebook.com/groups/%31%32%33/", "https://www.facebook.com/groups/../",
                          "https://www.facebook.com/groups/0/", "https://www.facebook.com/groups/123456/\n",
                          "https://www.facebook.com\\evil.invalid/groups/123456/", "javascript:alert(1)"):
                with self.subTest(value=value), self.assertRaises(radar.RadarError):
                    radar.group_url(value)
            for value in (GROUP_URL, GROUP_URL + "posts/0/", GROUP_URL + "posts/abc/", GROUP_URL + "posts/1/comments/2/",
                          "https://www.facebook.com/story.php?story_fbid=1&id=123456"):
                with self.subTest(value=value), self.assertRaises(radar.RadarError):
                    radar.post_url(value)
            network.assert_not_called()

    def test_settings_and_text_payloads_are_strict_and_bounded(self):
        baseline = radar.default_settings()
        invalid = [{**baseline, "monitoring": True}, {**baseline, "connected": True}, {**baseline, "notifications": 1},
                   {**baseline, "include": "racija"}, {**baseline, "include": ["a"] * 21}, {**baseline, "include": ["x" * 81]},
                   {**baseline, "exclude": [""]}, {**baseline, "include": ["\u0301"]}, {**baseline, "locations": ["bad\x00text"]},
                   {**baseline, "min_price": 60, "max_price": 50}, {**baseline, "unknown_price": True},
                   {**baseline, "unknown_location": "guess"}]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(radar.RadarError):
                radar.validate_settings(data)
        for data in (listing(currency="USD"), listing(credentials="never"), listing(photos=[]), listing(title=""),
                     listing(text="x" * 4001), listing(published_at="2026-01-02T10:00:00")):
            with self.subTest(keys=list(data)), self.assertRaises(radar.RadarError):
                radar._listing(data)
        text = '<img src=x onerror="alert(1)">'
        self.assertEqual(radar._listing(listing(title=text))["title"], text)
        self.assertEqual(radar._listing(listing())["published_at"], "2026-01-02T08:00:00+00:00")
        for query in ("status=unknown", "limit=500", "q=a&q=b", "cursor=x&cursor=y", "q=" + "x" * 201, "q=%00"):
            with self.subTest(query=query), self.assertRaises(radar.RadarError):
                radar.item_filters(query)


class RadarAnonymousHttpTests(unittest.TestCase):
    def test_real_handler_auth_and_strict_origin_gates_never_initialize_storage(self):
        import auto_parts_api as api
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), \
             patch.object(api, "admin", return_value=False) as admin, \
             patch.object(radar, "initialize", side_effect=AssertionError("No schema for anonymous requests")) as initialize, \
             patch.object(store, "connection", side_effect=AssertionError("No database for rejected requests")) as connection, http_server() as call:
            for path, data in (("/api/radar/state", None), ("/api/radar/items?status=new", None),
                               ("/api/radar/settings", {}), ("/api/radar/groups", {}),
                               ("/api/radar/groups/" + str(uuid.uuid4()) + "/delete", {}),
                               ("/api/radar/items/" + str(uuid.uuid4()), {}), ("/api/radar/monitoring", {"enabled": True})):
                with self.subTest(path=path):
                    code, response, headers = call(path, data)
                    self.assertEqual(code, 401)
                    self.assertEqual(set(response), {"error"})
                    self.assertEqual(headers["Cache-Control"], "no-store")
            for origin in (None, "null", ORIGIN + "/", "https://foreign.example", ORIGIN + ".evil.invalid"):
                admin.reset_mock()
                self.assertEqual(call("/api/radar/settings", {}, origin=origin)[0], 403)
                admin.assert_not_called()
            initialize.assert_not_called()
            connection.assert_not_called()

    def test_real_handler_has_no_connection_ingestion_or_activation_route(self):
        import auto_parts_api as api
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), patch.object(api, "admin", return_value=True), \
             patch.object(store, "connection", side_effect=AssertionError("No mutation is allowed")) as connection, http_server() as call:
            self.assertEqual(call("/api/radar/monitoring", {"enabled": True})[0], 409)
            for path in ("/api/radar/connect", "/api/radar/ingest", "/api/radar/credentials", "/api/radar/launch"):
                self.assertEqual(call(path, {"token": "SYNTHETIC_SECRET"})[0], 404)
            self.assertEqual(call("/api/radar/state", {})[0], 405)
            self.assertEqual(call("/api/radar/settings", {"revision": 1, "settings": {**radar.default_settings(), "monitoring": True}})[0], 400)
            self.assertEqual(call("/api/radar/monitoring", {"enabled": True, "connected": True})[0], 400)
            self.assertEqual(call("/api/radar/monitoring", raw="{broken")[0], 400)
            connection.assert_not_called()

    def test_unavailable_storage_redacts_exception_text(self):
        import auto_parts_api as api
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), patch.object(api, "admin", return_value=True), \
             patch.object(store, "connection", side_effect=RuntimeError("SECRET_DATABASE_URL_AND_PASSWORD")), http_server() as call:
            with self.assertLogs(level="WARNING") as logs:
                code, payload, _ = call("/api/radar/state")
            self.assertEqual(code, 503)
            self.assertNotIn("SECRET_", json.dumps(payload) + " ".join(logs.output))


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class RadarPostgresTests(unittest.TestCase):
    def test_confirmed_email_import_preserves_phone_and_other_settings(self):
        import auto_parts_settings as settings
        import auto_parts_website as website
        old = settings.save({"name":"AUTOVALTA","phone":"+37061111111",
                             "email":"old@autovalta-test.example",
                             "territory":"Klaipėda","purchase_budget":875,
                             "services":{"buy":True,"transport":False,"parts":True},
                             "advertising_plan":{"buy":False,"transport":False},
                             "transport_details":"Išsaugotas šablonas","revision":0})
        with patch.dict(os.environ,{settings.EMAIL_IMPORT_KEY:"fixture@autovalta-fixture.lt",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"0"}):
            self.assertEqual(settings.import_confirmed_email(),"applied")
            current = settings.read()
            self.assertEqual(current, {**old,"email":"fixture@autovalta-fixture.lt","revision":old["revision"]+1})
            self.assertTrue(settings.verify_confirmed_email())
            self.assertFalse(website.public_enabled())
            self.assertEqual(settings.import_confirmed_email(),"already_applied")
            self.assertEqual(settings.read(),current)
            edited=settings.save({"name":current["name"],"phone":current["phone"],
                                  "email":"updated@autovalta-fixture.lt","territory":current["territory"],
                                  "purchase_budget":875,"services":current["services"],"revision":current["revision"]})
            self.assertEqual(settings.import_confirmed_email(),"already_applied")
            self.assertEqual(settings.read(),edited)
            self.assertFalse(settings.verify_confirmed_email())

    def test_confirmed_email_import_blocks_public_mode_and_invalid_addresses(self):
        import auto_parts_settings as settings
        before=settings.read()
        with patch.dict(os.environ,{settings.EMAIL_IMPORT_KEY:"fixture@autovalta-fixture.lt",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"1"}):
            self.assertEqual(settings.import_confirmed_email(),"blocked_public")
        with patch.dict(os.environ,{settings.EMAIL_IMPORT_KEY:"fixture@example.com",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"0"}):
            with self.assertRaises(ValueError):
                settings.import_confirmed_email()
        self.assertEqual(settings.read(),before)
        with patch.dict(os.environ,{settings.EMAIL_IMPORT_KEY:"fixture@autovalta-fixture.lt",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"0"}):
            self.assertEqual(settings.import_confirmed_email(),"applied")
            self.assertTrue(settings.verify_confirmed_email())
            self.assertEqual(settings.read(),{**before,"email":"fixture@autovalta-fixture.lt","revision":1})

    def test_confirmed_phone_import_preserves_settings_and_never_reapplies(self):
        import auto_parts_settings as settings
        import auto_parts_website as website
        old = settings.save({"name":"AUTOVALTA","phone":"+37061111111",
                             "territory":"Klaipėda","purchase_budget":875,
                             "services":{"buy":True,"transport":False,"parts":True},
                             "advertising_plan":{"buy":False,"transport":False},
                             "transport_details":"Išsaugotas šablonas","revision":0})
        with patch.dict(os.environ,{settings.CONTACT_IMPORT_KEY:"+37062222222",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"0"}):
            self.assertEqual(settings.import_confirmed_phone(),"applied")
            current = settings.read()
            self.assertEqual(current, {**old,"phone":"+37062222222","revision":old["revision"]+1})
            self.assertTrue(settings.verify_confirmed_phone())
            self.assertFalse(website.public_enabled())
            self.assertEqual(settings.import_confirmed_phone(),"already_applied")
            self.assertEqual(settings.read(),current)
            edited=settings.save({"name":current["name"],"phone":"+37063333333",
                                  "territory":current["territory"],"purchase_budget":875,
                                  "services":current["services"],"revision":current["revision"]})
            self.assertEqual(settings.import_confirmed_phone(),"already_applied")
            self.assertEqual(settings.read(),edited)
            self.assertFalse(settings.verify_confirmed_phone())

    def test_confirmed_phone_import_invalid_or_public_mode_does_not_mutate(self):
        import auto_parts_settings as settings
        before=settings.read()
        with patch.dict(os.environ,{settings.CONTACT_IMPORT_KEY:"+37062222222",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"1"}):
            self.assertEqual(settings.import_confirmed_phone(),"blocked_public")
        with patch.dict(os.environ,{settings.CONTACT_IMPORT_KEY:"+37060000000",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"0"}):
            with self.assertRaises(ValueError):
                settings.import_confirmed_phone()
        self.assertEqual(settings.read(),before)
        with patch.dict(os.environ,{settings.CONTACT_IMPORT_KEY:"+37062222222",
                                    "AUTO_PARTS_WEBSITE_PUBLIC":"0"}):
            self.assertEqual(settings.import_confirmed_phone(),"applied")
            current=settings.read()
            self.assertEqual(current,{**before,"phone":"+37062222222","revision":1})
            self.assertTrue(settings.verify_confirmed_phone())

    def setUp(self):
        from psycopg import sql
        self.url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(self.url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
            raise RuntimeError("Refusing non-local test database")
        self.base = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url, "AUTO_PARTS_SESSION_SECRET": SECRET,
                                          "AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN, "AUTO_PARTS_WEBSITE_PUBLIC": "0"})
        self.base.start()
        self.schema = "radar_fixture_" + uuid.uuid4().hex
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.scope = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url + ("&" if "?" in self.url else "?") + "options=-csearch_path%3D" + self.schema})
        self.scope.start()
        store.initialize()
        with store.connection() as conn:
            radar.initialize(conn)

    def tearDown(self):
        from psycopg import sql
        self.scope.stop()
        try:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.base.stop()

    @contextmanager
    def http(self):
        import auto_parts_api as api
        import auto_parts_auth as auth
        token = auth.issue_session()
        api.register_session(token)
        with http_server(token) as call:
            yield call

    def group(self, *, number=123456, enabled=True):
        data = {"revision": radar.state()["revision"], "id": str(uuid.uuid4()), "name": "Sintetinė grupė",
                "url": "https://www.facebook.com/groups/" + str(number) + "/", "enabled": enabled}
        return radar.add_group(data), data

    def settings(self, **values):
        state = radar.state()
        return radar.update_settings({"revision": state["revision"], "settings": {**state["settings"], **values}})

    def test_known_observations_refresh_even_when_new_price_exceeds_filter(self):
        _, group = self.group()
        self.settings(max_price=1000, locations=["Klaipėda"])
        cases = (
            (lambda raw: radar.ingest(group["id"], raw),
             listing(31, price=700, title="Testinis automobilis", location="Klaipėda")),
            (radar.ingest_portal,
             listing(url="https://autoplius.lt/skelbimai/test-car-12345678.html",
                     price=700, title="Testinis automobilis", location="Klaipėda")),
        )
        for submit, raw in cases:
            with self.subTest(url=raw["url"]):
                item = submit(raw)["item"]
                item = radar.assess_item(item["id"], {"revision": item["revision"],
                    "resale": 950, "expenses": 100, **reviewed_costs(100),
                    "evidence_type": "buyer_offer", "evidence": "Sintetinis pasiūlymas"})["item"]
                self.assertEqual(radar.items("status=opportunities")["total"], 1)
                corrected = submit({**raw, "price": 1200, "location": "Vilnius"})
                self.assertTrue(corrected["accepted"])
                self.assertTrue(corrected["duplicate"])
                self.assertEqual(corrected["reason"], "updated_outside_filters")
                current = corrected["item"]
                self.assertEqual(current["id"], item["id"])
                self.assertEqual(current["price"], 1200)
                self.assertEqual(current["location"], "Vilnius")
                self.assertIsNone(current["assessment"])
                self.assertEqual(radar.items("status=opportunities")["total"], 0)
                self.assertEqual(submit({**raw, "price": 1200, "location": "Vilnius"})["item"], current)
                sold = radar.update_item(current["id"], {"revision": current["revision"], "status": "sold"})["item"]
                self.assertEqual(submit({**raw, "price": 1300})["item"]["status"], sold["status"])
        self.assertEqual(radar.state()["counts"]["all"], 0)
        self.assertEqual(radar.state()["counts"]["sold"], 2)

    def test_material_condition_change_archives_review_and_never_reuses_old_prices(self):
        _, group = self.group()
        cases = (
            (lambda raw: radar.ingest(group["id"], raw),
             listing(32, price=400, title="Testinis automobilis", location="Klaipėda", text="Tvarkingas")),
            (radar.ingest_portal, listing(url="https://www.facebook.com/marketplace/item/123456789/",
                 price=400, title="Testinis automobilis", location="Klaipėda", text="Tvarkingas")),
        )
        for submit, raw in cases:
            with self.subTest(url=raw["url"]):
                item = submit(raw)["item"]
                key = item["id"]
                data = {"revision": item["revision"], "resale": 700, "expenses": 100,
                        **reviewed_costs(100), "evidence_type": "buyer_offer",
                        "evidence": "Sintetinis pasiūlymas"}
                reviewed = radar.assess_item(key, data)["item"]
                self.assertTrue(reviewed["assessment"]["target_met"])
                self.assertEqual(submit(raw)["item"], reviewed)
                changed = dict(raw, text="Variklio gedimas")
                current = submit(changed)["item"]
                self.assertIsNone(current["assessment"])
                self.assertNotIn("assessment_history", current)
                self.assertEqual(radar.items("status=opportunities")["total"], 0)
                self.assertEqual(submit(changed)["item"], current)
                self.assertIsNone(radar.draft_prices(key)["suggestion"])
                with store.connection() as conn:
                    payload = conn.execute("SELECT payload FROM auto_parts_radar_items WHERE id=%s",
                                           (key,)).fetchone()[0]
                history = payload["assessment_history"]
                self.assertEqual(len(history), 1)
                self.assertEqual(history[0]["reason"], "source_changed")
                self.assertEqual(history[0]["assessment"]["expenses"], 100)
                self.assertEqual(history[0]["assessment"]["resale"], 700)
                updated = radar.assess_item(key, {"revision": current["revision"],
                    "target_resale": 450, "resale": 420, "evidence_type": "buyer_offer",
                    "evidence": "Naujas sintetinis pasiūlymas", "comparable_urls": [],
                    "review_confirmed": True})["item"]
                self.assertFalse(updated["assessment"]["target_met"])
                self.assertIsNone(updated["assessment"]["expenses"])
                self.assertEqual(submit(changed)["item"], updated)
                current = submit(dict(changed, text="Nevažiuoja"))["item"]
                self.assertIsNone(current["assessment"])
                with store.connection() as conn:
                    payload = conn.execute("SELECT payload FROM auto_parts_radar_items WHERE id=%s",
                                           (key,)).fetchone()[0]
                self.assertEqual(len(payload["assessment_history"]), 2)
                self.assertEqual(payload["assessment_history"][0], history[0])

    def test_unreviewed_estimate_and_duplicate_comparables_never_qualify(self):
        raw = listing(url="https://autoplius.lt/skelbimai/test-car-12345678.html",
                      price=500, title="Sintetinis automobilis", location="Klaipėda")
        item = radar.ingest_portal(raw)["item"]
        data = {"revision": item["revision"], "resale": 1000, "expenses": 200,
                "evidence_type": "comparable", "evidence": "Sintetiniai palyginimai"}
        unreviewed = radar.assess_item(item["id"], data)["item"]
        self.assertEqual(unreviewed["assessment"]["estimated_profit"], 300)
        self.assertFalse(unreviewed["assessment"]["target_met"])
        self.assertIsNone(unreviewed["assessment"]["max_purchase_price"])
        self.assertEqual(radar.items("status=opportunities")["total"], 0)
        data = {**data, "revision": unreviewed["revision"], **reviewed_costs(200)}
        source = "https://autoplius.lt/skelbimai/sintetinis-automobilis-12345679.html"
        other = "https://www.skelbiu.lt/skelbimai/sintetinis-automobilis-12345680.html"
        for changes in ({"cost_breakdown": None},
                        {"cost_breakdown": {**data["cost_breakdown"], "reserve": 1}},
                        {"comparable_urls": [source, source + "?ref=phone"]},
                        {"comparable_urls": [raw["url"], other]}):
            with self.assertRaises(radar.RadarError):
                radar.assess_item(item["id"], {**data, **changes})
        self.assertEqual(radar.state()["counts"]["opportunities"], 0)
        reviewed = radar.assess_item(item["id"], {**data, "comparable_urls": [source, other]})["item"]
        self.assertTrue(reviewed["assessment"]["review_confirmed"])
        self.assertTrue(reviewed["assessment"]["target_met"])
        self.assertEqual(reviewed["assessment"]["max_purchase_price"], 900)
        self.assertEqual(reviewed["assessment"]["gross_difference"], 500)
        self.assertEqual(reviewed["assessment"]["verification"], "owner_reported")
        self.assertEqual(radar.items("status=opportunities")["total"], 1)

    def test_gross_selection_keeps_expenses_and_separates_target_and_quick_price(self):
        item = radar.ingest_portal(listing(
            url="https://autoplius.lt/skelbimai/test-car-12345678.html", price=100))["item"]
        previous = radar.assess_item(item["id"], {"revision": item["revision"],
            "resale": 200, "expenses": 150, **reviewed_costs(150),
            "evidence_type": "buyer_offer", "evidence": "Sintetinis pasiūlymas"})["item"]
        self.assertEqual(previous["assessment"]["gross_difference"], 100)
        self.assertEqual(previous["assessment"]["estimated_profit"], -50)
        self.assertTrue(previous["assessment"]["target_met"])
        data = {"revision": previous["revision"], "target_resale": 400, "resale": 180,
                "evidence_type": "buyer_offer", "evidence": "Sintetinis pasiūlymas",
                "comparable_urls": [], "review_confirmed": True}
        result = radar.assess_item(item["id"], data)["item"]["assessment"]
        self.assertEqual(result["target_resale"], 400)
        self.assertEqual(result["resale"], 180)
        self.assertEqual(result["minimum_sale_price"], 200)
        self.assertEqual(result["gross_difference"], 300)
        self.assertEqual(result["max_purchase_price"], 300)
        self.assertEqual(result["expenses"], 150)
        self.assertEqual(result["cost_breakdown"]["repair"], 150)
        self.assertEqual(radar.items("status=opportunities")["total"], 1)

    def test_owner_assessment_lifecycle_and_exact_source_reimport(self):
        raw = listing(url="https://autoplius.lt/skelbimai/test-car-12345678.html", price=700)
        item = radar.ingest_portal(raw)["item"]
        data = {"revision": item["revision"], "resale": 950, "expenses": 150, **reviewed_costs(150),
                "evidence_type": "buyer_offer", "evidence": "Sintetinis pirkėjo pasiūlymas"}
        path = "/api/radar/items/" + item["id"] + "/assessment"
        with self.http() as call:
            self.assertEqual(call(path, data, authorized=False)[0], 401)
            self.assertEqual(call(path, data, origin="https://foreign.example")[0], 403)
            self.assertEqual(call(path, {**data, "evidence": ""})[0], 400)
            code, result, _ = call(path, data)
            self.assertEqual(code, 200)
            assessment = result["item"]["assessment"]
            self.assertEqual(assessment["estimated_profit"], 100)
            self.assertEqual(assessment["max_purchase_price"], 850)
            self.assertEqual(assessment["gross_difference"], 250)
            self.assertTrue(assessment["target_met"])
            self.assertEqual(assessment["verification"], "owner_reported")
            self.assertEqual(call(path, data)[0], 409)
            current = result["item"]
            self.assertEqual(call(path, {**data, "revision": current["revision"]})[1]["item"]["revision"], current["revision"])
            self.assertEqual(radar.ingest_portal(raw)["item"]["assessment"], assessment)
            self.assertIsNone(radar.ingest_portal({**raw, "price": 800})["item"]["assessment"])
            current = radar.items()["items"][0]
            loss = call(path, {**data, "revision": current["revision"], "resale": 700})[1]["item"]["assessment"]
            self.assertEqual(loss["estimated_profit"], -250)
            self.assertFalse(loss["target_met"])
            self.assertEqual(loss["max_purchase_price"], 600)
            current = radar.items()["items"][0]
            below = call(path, {**data, "revision": current["revision"], "resale": 99.99})[1]["item"]["assessment"]
            self.assertIsNone(below["max_purchase_price"])
            current = radar.items()["items"][0]
            zero = call(path, {**data, "revision": current["revision"], "resale": 100})[1]["item"]["assessment"]
            self.assertEqual(zero["max_purchase_price"], 0)
            current = radar.items()["items"][0]
            sold = radar.update_item(current["id"], {"revision": current["revision"], "status": "sold"})["item"]
            self.assertEqual(call(path, {**data, "revision": sold["revision"]})[0], 400)

    def test_opportunities_use_private_evidence_budget_and_active_status(self):
        def candidate(index, price, profit=None, status="new"):
            raw = listing(url=f"https://autoplius.lt/skelbimai/test-car-{12345000+index}.html",
                          price=price, title="Sintetinis automobilis")
            item = radar.ingest_portal(raw)["item"]
            if profit is not None:
                item = radar.assess_item(item["id"], {"revision": item["revision"],
                    "resale": price + profit, "expenses": 50, **reviewed_costs(50),
                    "evidence_type": "buyer_offer", "evidence": "Sintetinis pasiūlymas"})["item"]
            if status != "new":
                item = radar.update_item(item["id"], {"revision": item["revision"], "status": status})["item"]
            return raw, item
        first_raw, first = candidate(1, 700, 100)
        _, second = candidate(2, 1000, 100, "contacted")
        candidate(3, 1000.01, 150)
        candidate(4, 600, 99.99)
        candidate(5, 500)
        candidate(6, None)
        candidate(7, 400, 200, "sold")
        candidate(8, 300, 200, "dismissed")
        result = radar.items("status=opportunities&order=price")
        self.assertEqual([item["id"] for item in result["items"]], [first["id"], second["id"]])
        self.assertEqual(radar.state()["counts"]["opportunities"], 2)
        with self.http() as call:
            self.assertEqual(call("/api/radar/items?status=opportunities", authorized=False)[0], 401)
            self.assertEqual(call("/api/radar/items?status=opportunities")[1]["total"], 2)
        self.settings(max_price=800)
        self.assertEqual(radar.items("status=opportunities")["total"], 1)
        self.settings(max_price=None)
        radar.ingest_portal({**first_raw, "price": 701})
        self.assertEqual(radar.items("status=opportunities")["total"], 1)

    def test_business_budget_caps_opportunities_and_invalidates_old_cursor(self):
        import auto_parts_settings as settings
        def budget(value):
            current = settings.read()
            return settings.save({"name": current["name"], "phone": current["phone"],
                "territory": current["territory"], "purchase_budget": str(value),
                "services": current["services"], "revision": current["revision"]})
        for index in range(radar.PAGE_SIZE + 1):
            item = radar.ingest_portal(listing(
                url=f"https://autoplius.lt/skelbimai/test-car-{12346000+index}.html",
                price=900))["item"]
            radar.assess_item(item["id"], {"revision": item["revision"],
                "resale": 1100, "expenses": 50, **reviewed_costs(50), "evidence_type": "buyer_offer",
                "evidence": "Sintetinis pasiūlymas"})
        budget(1200)
        self.settings(max_price=1500)
        self.assertEqual(radar.state()["opportunity_budget"], 1200)
        page = radar.items("status=opportunities&order=price")
        self.assertTrue(page["has_more"])
        budget(800)
        self.assertEqual(radar.state()["opportunity_budget"], 800)
        self.assertEqual(radar.state()["counts"]["opportunities"], 0)
        self.assertEqual(radar.items("status=opportunities")["total"], 0)
        with self.assertRaises(radar.RadarError):
            radar.items("status=opportunities&order=price&cursor="+page["next_cursor"])
        budget(1200)
        self.settings(max_price=850)
        self.assertEqual(radar.state()["opportunity_budget"], 850)
        self.assertEqual(radar.items("status=opportunities")["total"], 0)

    def seed_groups(self, count=499):
        # Prepare capacity efficiently in this test's disposable schema. The
        # boundary writes below still use the real API and transaction locks.
        rows = []
        for index in range(count):
            name, url = "Paruošta grupė " + str(index + 1), "https://www.facebook.com/groups/" + str(700000 + index) + "/"
            rows.append((str(uuid.uuid4()), name, url, False, radar._hash([name, url, False])))
        with store.connection() as conn:
            radar._config(conn, write=True)
            with conn.cursor() as cursor:
                cursor.executemany("""INSERT INTO auto_parts_radar_groups (id,name,url,enabled,creation_hash)
                    VALUES (%s,%s,%s,%s,%s)""", rows)
            conn.execute("UPDATE auto_parts_radar_config SET revision=revision+%s WHERE id=1", (count,))
        return radar.state()

    def seed(self, count=65):
        state, data = self.group()
        group = state["groups"][0]
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = []
        for index in range(count):
            raw = listing(index + 1, title="Žibintas 100%_" if index == 3 else "Racija " + str(index),
                          location="Klaipėda" if index % 2 else "Šiauliai")
            payload = radar._listing(raw)
            payload["group"] = {key: group[key] for key in ("id", "name", "url")}
            searchable = radar.normalize(" ".join((payload["title"], payload["text"], payload["location"], group["name"])))
            rows.append((str(uuid.uuid4()), data["id"], payload["url"], json.dumps(payload, ensure_ascii=False), searchable,
                         radar._hash(payload), ("new", "seen", "contacted", "dismissed")[index % 4], start + timedelta(microseconds=index)))
        with store.connection() as conn:
            radar._config(conn, write=True)
            with conn.cursor() as cursor:
                cursor.executemany("""INSERT INTO auto_parts_radar_items
                    (id,group_id,source_key,payload,search_text,content_hash,status,first_seen_at)
                    VALUES (%s,%s,%s,%s::jsonb,%s,%s,%s,%s)""", rows)
            conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        return group

    def test_owner_http_preferences_persist_but_connection_monitoring_and_notifications_stay_off(self):
        with self.http() as call:
            code, state, _ = call("/api/radar/state")
            self.assertEqual(code, 200)
            self.assertEqual(state["revision"], 1)
            self.assertEqual(state["max_groups"], 500)
            self.assertEqual(state["groups"], [])
            self.assertEqual(state["counts"], {"all": 0, "opportunities": 0, "new": 0, "seen": 0, "contacted": 0, "dismissed": 0, "sold": 0})
            settings = {**state["settings"], "include": ["RACIJA"], "notifications": True}
            code, saved, _ = call("/api/radar/settings", {"revision": state["revision"], "settings": settings})
            self.assertEqual(code, 200)
            self.assertEqual(saved["settings"], settings)
            self.assertEqual(saved["revision"], 2)
            self.assertEqual(call("/api/radar/settings", {"revision": 1, "settings": radar.default_settings()})[0], 409)
            self.assertEqual(call("/api/radar/settings", {"revision": 2, "settings": settings}, origin=None)[0], 403)
            self.assertEqual(call("/api/radar/monitoring", {"enabled": True})[0], 409)
            code, disabled, _ = call("/api/radar/monitoring", {"enabled": False})
            self.assertEqual(code, 200)
            for observed in (saved, disabled, radar.state()):
                self.assertEqual(observed["connection"], "disconnected")
                self.assertIs(observed["monitoring"], False)
                self.assertIs(observed["can_enable"], False)
                self.assertIs(observed["notifications_active"], False)
                self.assertIsNone(observed["last_checked_at"])
            self.assertEqual(call("/api/radar/items")[1], {"items": [], "total": 0, "has_more": False, "next_cursor": None})
            self.assertEqual(call("/api/radar/state", authorized=False)[0], 401)
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inventory").fetchone()[0], 0)
            self.assertIsNone(conn.execute("SELECT to_regclass('auto_parts_push_config')").fetchone()[0])
            self.assertIsNone(conn.execute("SELECT to_regclass('auto_parts_push_outbox')").fetchone()[0])

    def test_group_http_idempotency_edits_and_delete_cannot_resurrect_stale_data(self):
        data = {"revision": 1, "id": str(uuid.uuid4()), "name": "Pradinė grupė", "url": "https://m.facebook.com/groups/123456/?ref=share", "enabled": True}
        with self.http() as call:
            code, added, _ = call("/api/radar/groups", data)
            self.assertEqual(code, 200)
            self.assertEqual(added["groups"][0]["url"], GROUP_URL)
            self.assertIs(added["monitoring"], False)
            self.assertEqual(call("/api/radar/groups", data)[1], added)
            duplicate = {**data, "id": str(uuid.uuid4()), "revision": added["revision"], "url": GROUP_URL}
            self.assertEqual(call("/api/radar/groups", duplicate)[0], 409)
            changed = {"revision": added["revision"], "name": "Pakeista grupė", "url": GROUP_URL, "enabled": False}
            code, edited, _ = call("/api/radar/groups/" + data["id"], changed)
            self.assertEqual(code, 200)
            self.assertEqual(edited["groups"][0]["revision"], 2)
            self.assertEqual(call("/api/radar/groups/" + data["id"], changed)[0], 409)
            self.assertEqual(call("/api/radar/groups", data)[1], edited)
            self.assertEqual(call("/api/radar/groups", {**data, "name": "Kita"})[0], 409)
            code, deleted, _ = call("/api/radar/groups/" + data["id"] + "/delete", {"revision": edited["revision"]})
            self.assertEqual(code, 200)
            self.assertEqual(deleted["groups"], [])
            self.assertEqual(call("/api/radar/groups", data)[0], 409)
            self.assertEqual(call("/api/radar/groups/" + data["id"] + "/delete", {"revision": deleted["revision"]})[0], 404)
            fresh = {**data, "id": str(uuid.uuid4()), "revision": deleted["revision"]}
            self.assertEqual(call("/api/radar/groups", fresh)[0], 200)

    def test_500_group_http_capacity_keeps_retries_edits_and_released_slot(self):
        initial = self.seed_groups()
        self.assertEqual(len(initial["groups"]), 499)
        self.assertEqual(initial["max_groups"], 500)
        added_data = {"revision": initial["revision"], "id": str(uuid.uuid4()), "name": "Penki šimtai",
                      "url": GROUP_URL, "enabled": True}
        with self.http() as call:
            code, full, _ = call("/api/radar/groups", added_data)
            self.assertEqual(code, 200)
            self.assertEqual(len(full["groups"]), 500)
            self.assertEqual(full["max_groups"], 500)
            self.assertIs(full["monitoring"], False)
            self.assertEqual(call("/api/radar/state")[1], full)
            self.assertEqual(len({group["id"] for group in full["groups"]}), 500)

            overflow = {"revision": full["revision"], "id": str(uuid.uuid4()), "name": "Virš ribos",
                        "url": "https://www.facebook.com/groups/999999/", "enabled": False}
            code, problem, _ = call("/api/radar/groups", overflow)
            self.assertEqual(code, 400)
            self.assertIn("500", problem["error"])
            self.assertEqual(radar.state(), full)
            self.assertEqual(call("/api/radar/groups", added_data)[1], full)

            edit = {"revision": full["revision"], "name": "Pataisyta penki šimtai", "url": GROUP_URL, "enabled": False}
            code, edited, _ = call("/api/radar/groups/" + added_data["id"], edit)
            self.assertEqual(code, 200)
            self.assertEqual(len(edited["groups"]), 500)
            current = next(group for group in edited["groups"] if group["id"] == added_data["id"])
            self.assertEqual(current["name"], edit["name"])
            self.assertIs(current["enabled"], False)
            self.assertEqual(call("/api/radar/groups", added_data)[1], edited)

            code, available, _ = call("/api/radar/groups/" + added_data["id"] + "/delete", {"revision": edited["revision"]})
            self.assertEqual(code, 200)
            self.assertEqual(len(available["groups"]), 499)
            self.assertEqual(call("/api/radar/groups", added_data)[0], 409)
            code, refilled, _ = call("/api/radar/groups", {**overflow, "revision": available["revision"]})
            self.assertEqual(code, 200)
            self.assertEqual(len(refilled["groups"]), 500)
            self.assertIn(overflow["id"], {group["id"] for group in refilled["groups"]})
            with store.connection() as conn:
                active, total = conn.execute("SELECT count(*) FILTER (WHERE deleted_at IS NULL),count(*) FROM auto_parts_radar_groups").fetchone()
                self.assertEqual((active, total), (500, 501))

    def test_two_concurrent_adds_at_499_leave_exactly_500_groups(self):
        initial = self.seed_groups()
        candidates = [{"revision": initial["revision"], "id": str(uuid.uuid4()), "name": "Lygiagreti " + str(index),
                       "url": "https://www.facebook.com/groups/" + str(900000 + index) + "/", "enabled": False}
                      for index in range(2)]
        gate = threading.Barrier(2)
        def add(data):
            gate.wait(timeout=5)
            try:
                radar.add_group(data)
                return data["id"], 200
            except radar.RadarError as error:
                return data["id"], error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = dict(pool.map(add, candidates))
        self.assertCountEqual(outcomes.values(), [200, 409])
        current = radar.state()
        self.assertEqual(len(current["groups"]), 500)
        self.assertEqual(current["max_groups"], 500)
        self.assertEqual(current["revision"], initial["revision"] + 1)
        saved = {group["id"] for group in current["groups"]}
        for candidate in candidates:
            self.assertEqual(candidate["id"] in saved, outcomes[candidate["id"]] == 200)
        rejected = next(data for data in candidates if outcomes[data["id"]] == 409)
        with self.assertRaises(radar.RadarError) as rejected_at_capacity:
            radar.add_group({**rejected, "revision": current["revision"]})
        self.assertEqual(rejected_at_capacity.exception.status, 400)
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_radar_groups WHERE deleted_at IS NULL").fetchone()[0], 500)

    def test_racing_configuration_writes_are_atomic(self):
        revision = radar.state()["revision"]
        gate = threading.Barrier(2)
        def save(word):
            gate.wait(timeout=5)
            try:
                return radar.update_settings({"revision": revision, "settings": {**radar.default_settings(), "include": [word]}})["revision"]
            except radar.RadarConflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, ("racija", "žibintas")))
        self.assertEqual(results.count("conflict"), 1)
        self.assertEqual(radar.state()["revision"], revision + 1)

    def test_concurrent_create_retries_keep_one_group_and_cannot_reinterpret_id(self):
        data = {"revision": 1, "id": str(uuid.uuid4()), "name": "Viena grupė", "url": GROUP_URL, "enabled": True}
        gate = threading.Barrier(2)
        def add(_):
            gate.wait(timeout=5)
            return radar.add_group(data)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(add, range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(radar.state()["groups"]), 1)
        self.assertEqual(radar.state()["revision"], 2)
        with self.assertRaises(radar.RadarConflict):
            radar.add_group({**data, "url": "https://www.facebook.com/groups/654321/"})

    def test_stored_filters_gate_future_ingestion_and_no_fields_are_inferred(self):
        state, data = self.group(enabled=False)
        self.assertEqual(radar.ingest(data["id"], listing())["reason"], "group_disabled")
        radar.edit_group(data["id"], {"revision": state["revision"], "name": data["name"], "url": GROUP_URL, "enabled": True})
        self.settings(include=["RACIJA", "Zibintas"], exclude=["remontui"], locations=["Siauliai", "Klaipeda"],
                      min_price=40, max_price=60, unknown_price="exclude", unknown_location="exclude")
        for index, values in enumerate(({"text": "remontui"}, {"title": "Durys"}, {"price": 61}, {"price": None}, {"location": ""}, {"location": "Vilnius"}), 1):
            with self.subTest(values=values):
                result = radar.ingest(data["id"], listing(index, **values))
                self.assertFalse(result["accepted"])
                self.assertEqual(result["reason"], "filtered")
        accepted = radar.ingest(data["id"], listing(7, title="Žibintas", location="KLAIPĖDA"))
        self.assertTrue(accepted["accepted"])
        self.assertEqual(radar.items("q=klaipeda")["total"], 1)
        self.assertEqual(radar.items("q=zibintas")["items"][0]["title"], "Žibintas")
        self.settings(unknown_price="include", unknown_location="include")
        unknown = radar.ingest(data["id"], listing(8, price=None, location="", text="Kaina 50, Šiauliai"))["item"]
        self.assertIsNone(unknown["price"])
        self.assertEqual(unknown["location"], "")
        with self.assertRaises(radar.RadarError):
            radar.ingest(data["id"], listing(9, url="https://www.facebook.com/groups/999/posts/9/"))
        self.assertEqual(radar.state()["counts"]["all"], 2)

    def test_manual_owner_capture_private_filtered_and_idempotent(self):
        _, group = self.group()
        data = {"group_id": group["id"], "listing": listing()}
        with self.http() as call:
            self.assertEqual(call("/api/radar/manual", data, authorized=False)[0], 401)
            self.assertEqual(call("/api/radar/manual", data, origin=None)[0], 403)
            self.assertEqual(call("/api/radar/manual", {**data, "token": "not-allowed"})[0], 400)
            code, saved, _ = call("/api/radar/manual", data)
            self.assertEqual(code, 200)
            self.assertTrue(saved["accepted"])
            self.assertFalse(saved["duplicate"])
            self.assertEqual(call("/api/radar/manual", data)[1]["item"], saved["item"])
            self.assertTrue(call("/api/radar/manual", data)[1]["duplicate"])
            self.assertEqual(call("/api/radar/items")[1]["total"], 1)
            self.assertEqual(call("/api/radar/items", authorized=False)[0], 401)
            self.assertEqual(call("/api/radar/manual", {**data, "listing": listing(2, url="https://www.facebook.com/groups/999/posts/2/")})[0], 400)
            self.settings(max_price=1)
            rejected = call("/api/radar/manual", {**data, "listing": listing(2)})[1]
            self.assertEqual(rejected["reason"], "filtered")
            self.assertEqual(call("/api/radar/items")[1]["total"], 1)
            self.assertFalse(call("/api/radar/state")[1]["monitoring"])
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inventory").fetchone()[0], 0)
            self.assertIsNone(conn.execute("SELECT to_regclass('auto_parts_push_outbox')").fetchone()[0])

    def test_exact_original_dedup_preserves_status_and_updates_readded_group_link(self):
        _, group = self.group()
        first = radar.ingest(group["id"], listing())["item"]
        seen = radar.update_item(first["id"], {"revision": first["revision"], "status": "seen"})["item"]
        duplicate = radar.ingest(group["id"], listing(url="https://m.facebook.com/groups/123456/permalink/1/?ref=share"))
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["item"], seen)
        changed = radar.ingest(group["id"], listing(price=45, text="Atnaujinta"))["item"]
        self.assertEqual(changed["id"], first["id"])
        self.assertEqual(changed["status"], "seen")
        self.assertEqual(changed["revision"], seen["revision"] + 1)
        second = radar.ingest(group["id"], listing(2, price=45, text="Atnaujinta"))["item"]
        self.assertNotEqual(second["id"], first["id"])
        radar.delete_group(group["id"], {"revision": radar.state()["revision"]})
        with self.assertRaises(radar.RadarNotFound):
            radar.ingest(group["id"], listing(3))
        self.assertEqual(radar.items()["total"], 2)
        self.assertEqual(radar.items()["items"][0]["group"]["url"], GROUP_URL)
        _, replacement = self.group()
        reopened = radar.ingest(replacement["id"], listing(price=45, text="Atnaujinta"))["item"]
        self.assertEqual(reopened["id"], first["id"])
        self.assertEqual(reopened["status"], "seen")
        self.assertEqual(reopened["group"]["id"], replacement["id"])
        with store.connection() as conn:
            linked = conn.execute("SELECT group_id FROM auto_parts_radar_items WHERE id=%s", (first["id"],)).fetchone()[0]
            self.assertEqual(str(linked), replacement["id"])

    def test_concurrent_identical_observations_create_only_one_listing(self):
        _, group = self.group()
        gate = threading.Barrier(2)
        def ingest(_):
            gate.wait(timeout=5)
            return radar.ingest(group["id"], listing())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(ingest, range(2)))
        self.assertEqual(sum(result["duplicate"] for result in results), 1)
        self.assertEqual(results[0]["item"]["id"], results[1]["item"]["id"])
        self.assertEqual(radar.items()["total"], 1)

    def test_500_private_rows_page_uniquely_and_full_search_is_literal(self):
        self.seed(500)
        ids, cursor, pages = [], "", 0
        while True:
            page = radar.items(urlencode({"cursor": cursor}))
            self.assertEqual(page["total"], 500)
            self.assertLessEqual(len(page["items"]), 24)
            ids.extend(item["id"] for item in page["items"])
            pages += 1
            if not page["has_more"]:
                self.assertIsNone(page["next_cursor"])
                break
            self.assertIsInstance(page["next_cursor"], str)
            cursor = page["next_cursor"]
            self.assertLess(pages, 30)
        self.assertEqual(pages, 21)
        self.assertEqual(len(ids), 500)
        self.assertEqual(len(set(ids)), 500)
        beyond = radar.items(urlencode({"q": "ZIBINTAS 100%_"}))
        self.assertEqual(beyond["total"], 1)
        self.assertEqual(beyond["items"][0]["title"], "Žibintas 100%_")
        self.assertEqual(radar.items("q=Klaipeda")["total"], 250)
        self.assertEqual(radar.items("status=new")["total"], 125)
        with self.http() as call:
            code, first, headers = call("/api/radar/items?status=new&q=Siauliai")
            self.assertEqual(code, 200)
            self.assertEqual(first["total"], 125)
            self.assertEqual(len(first["items"]), 24)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(call("/api/radar/items", authorized=False)[0], 401)
        for item in beyond["items"]:
            self.assertEqual(set(item), {*radar._ITEM_FIELDS, "id", "status", "revision", "first_seen_at", "updated_at", "assessment"})
            self.assertNotIn("search_text", item)
            self.assertNotIn("content_hash", item)

    def test_cursor_signature_query_binding_expiry_and_feed_changes_require_refresh(self):
        self.seed()
        first = radar.items()
        cursor = first["next_cursor"]
        for query in ("cursor=broken", urlencode({"cursor": cursor + "x"}), urlencode({"cursor": cursor, "q": "racija"}),
                      urlencode({"cursor": cursor, "status": "new"}), "status=new&status=seen", "limit=1000"):
            with self.subTest(query=query), self.assertRaises(radar.RadarError):
                radar.items(query)
        with patch.object(radar, "_now", return_value=radar._now() + timedelta(seconds=radar.CURSOR_TTL + 1)):
            with self.assertRaises(radar.RadarError):
                radar.items(urlencode({"cursor": cursor}))
        item = first["items"][0]
        radar.update_item(item["id"], {"revision": item["revision"], "status": "contacted" if item["status"] != "contacted" else "seen"})
        with self.http() as call:
            code, problem, _ = call("/api/radar/items?" + urlencode({"cursor": cursor}))
            self.assertEqual(code, 400)
            self.assertIn("Atnaujinkite", problem["error"])
        self.assertEqual(radar.items()["total"], 65)

    def test_cheapest_order_is_global_and_unknown_prices_sort_last(self):
        for index in range(65):
            amount = None if index % 7 == 0 else (index % 5) * 100 + 0.25
            result = radar.ingest_portal(listing(url=f"https://autoplius.lt/skelbimai/test-car-{100000+index}.html",
                                               price=amount, title="Testinis automobilis"))
            self.assertTrue(result["accepted"])
        values, ids, cursor = [], [], ""
        while True:
            page = radar.items(urlencode({"order": "price", "cursor": cursor}))
            self.assertEqual(page["total"], 65)
            values.extend(item["price"] for item in page["items"])
            ids.extend(item["id"] for item in page["items"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
            with self.assertRaises(radar.RadarError):
                radar.items(urlencode({"order": "recent", "cursor": cursor}))
        self.assertEqual(len(set(ids)), 65)
        self.assertEqual(values, sorted(values, key=lambda value: (value is None, value or 0)))
        self.assertEqual(values[-1], None)
        with self.assertRaises(radar.RadarError):
            radar.items("order=invalid")

    def test_mobile_portal_aliases_share_identity_and_preserve_sold_state(self):
        for host, desktop in (("m.autoplius.lt", "autoplius.lt"),
                              ("m.skelbiu.lt", "www.skelbiu.lt")):
            path = "/skelbimai/sintetinis-automobilis-12345678.html"
            mobile = "https://" + host + path + "?ref=phone"
            canonical = "https://" + desktop + path
            self.assertEqual(radar.portal_original(mobile), radar.portal_original(canonical))
            item = radar.ingest_portal(listing(url=mobile, title="Testinis automobilis", location="Klaipėda", price=500))["item"]
            self.assertEqual(item["url"], canonical)
            updated = radar.update_item(item["id"], {"revision": item["revision"], "status": "sold"})["item"]
            duplicate = radar.ingest_portal(listing(url=canonical, title="Testinis automobilis", location="Klaipėda", price=450))
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["item"]["id"], updated["id"])
            self.assertEqual(duplicate["item"]["status"], "sold")
            for invalid in ("https://" + host + ".example" + path,
                            "https://" + host + "@example.org" + path,
                            "https://" + host + "/skelbimai/naudoti-automobiliai"):
                with self.assertRaises(radar.RadarError):
                    radar.portal_original(invalid)
        self.assertEqual(radar.items()["total"], 0)

    def test_standalone_portal_capture_requires_owner_and_deduplicates_by_source_id(self):
        raw = listing(url="https://autoplius.lt/skelbimai/test-car-12345678.html?tracking=private",
                      title="Testinis automobilis", price=500, location="Klaipėda")
        with self.http() as call:
            self.assertEqual(call("/api/radar/portal", raw, authorized=False)[0], 401)
            self.assertEqual(call("/api/radar/portal", raw, origin="https://foreign.example")[0], 403)
            code, result, _ = call("/api/radar/portal", raw)
            self.assertEqual(code, 200)
            self.assertTrue(result["accepted"])
            item = result["item"]
            self.assertIsNone(item["group"]["id"])
            self.assertEqual(item["group"]["name"], "Autoplius.lt")
            self.assertNotIn("tracking", item["url"])
            code, edited, _ = call("/api/radar/portal", {**raw, "url": "https://www.autoplius.lt/skelbimai/renamed-12345678.html", "price": 450})
            self.assertEqual(code, 200)
            self.assertTrue(edited["duplicate"])
            self.assertEqual(edited["item"]["id"], item["id"])
            self.assertEqual(edited["item"]["price"], 450)
            self.assertEqual(call("/api/radar/items")[1]["total"], 1)
            for url in ("https://autoplius.lt/skelbimai/naudoti-automobiliai",
                        "https://autoplius.lt.evil.example/skelbimai/car-12345678.html",
                        "https://www.facebook.com/share/12345678/",
                        "https://www.autoplius.lt@evil.example/skelbimai/car-12345678.html"):
                self.assertEqual(call("/api/radar/portal", {**raw, "url": url})[0], 400)
            for url in ("https://www.skelbiu.lt/skelbimai/car-12345678.html",
                        "https://autogidas.lt/skelbimas/car-12345678.html",
                        "https://www.facebook.com/marketplace/item/12345678/"):
                self.assertEqual(call("/api/radar/portal", {**raw, "url": url})[0], 200)
            self.assertEqual(call("/api/radar/items")[1]["total"], 4)
            self.assertFalse(call("/api/radar/state")[1]["notifications_active"])
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inventory").fetchone()[0], 0)

    def test_linked_car_draft_reads_only_current_reviewed_sale_suggestions(self):
        from PIL import Image
        from io import BytesIO
        import auto_parts_valuation_queue as queue
        raw=listing(title="Testinis automobilis",price=400,
                    url="https://autoplius.lt/skelbimai/testinis-automobilis-123456789.html")
        item=radar.ingest_portal(raw)["item"]
        key=item["id"]
        self.assertIsNone(radar.draft_prices(key)["suggestion"])
        image=BytesIO(); Image.new("RGB",(64,64),"blue").save(image,format="PNG")
        photo="/api/image/"+store.put_image(image.getvalue(),"image/png")
        queue.enqueue_details(key,[photo],item["title"],mode="manual_car",radar_id=key)
        assessment=dict(target_resale=700,resale=550,evidence_type="buyer_offer",
                        evidence="Testinis vertinimas",comparable_urls=[])
        item=radar.assess_item(key,dict(assessment,revision=item["revision"],review_confirmed=False))["item"]
        self.assertIsNone(radar.draft_prices(key)["suggestion"])
        item=radar.assess_item(key,dict(assessment,revision=item["revision"],review_confirmed=True))["item"]
        self.assertEqual(radar.draft_prices(key)["suggestion"],
                         dict(target=700,quick=550,radar_id=key,radar_revision=item["revision"]))
        item=radar.assess_item(key,dict(assessment,resale=None,revision=item["revision"],review_confirmed=True))["item"]
        self.assertIsNone(radar.draft_prices(key)["suggestion"]["quick"])
        item=radar.ingest_portal(dict(raw,price=420))["item"]
        self.assertIsNone(radar.draft_prices(key)["suggestion"])
        item=radar.assess_item(key,dict(assessment,revision=item["revision"],review_confirmed=True))["item"]
        queue.save_draft(key,dict(name=item["title"],description="Testas",market=720,quick=560,kind="car",
                                  purchase_cost=350,purchased_on=datetime.now(timezone.utc).date().isoformat(),
                                  edit_revision=0))
        self.assertIsNone(radar.draft_prices(key)["suggestion"])
        draft=next(job["draft"] for job in queue.list_requests(key) if job["id"]==key)
        self.assertEqual((draft["market"],draft["quick"],draft["purchase_cost_cents"]),(720,560,35000))

    def test_radar_registration_has_stable_private_draft_and_one_inventory_record(self):
        from PIL import Image
        from io import BytesIO
        import auto_parts_valuation_queue as queue
        from auto_parts_api import public_item
        item=radar.ingest_portal(listing(title='Testinis automobilis',price=500,
            url='https://autoplius.lt/skelbimai/testinis-automobilis-123456789.html'))['item']
        key=item['id']
        item=radar.assess_item(key,{'revision':item['revision'],'resale':750,'expenses':50,**reviewed_costs(50),
            'evidence_type':'buyer_offer','evidence':'Sintetinis testinis pasiūlymas'})['item']
        self.assertEqual(radar.items('status=opportunities')['total'],1)
        self.assertEqual(radar.state()['counts']['opportunities'],1)
        image=BytesIO(); Image.new('RGB',(64,64),'blue').save(image,format='PNG')
        photo='/api/image/'+store.put_image(image.getvalue(),'image/png')
        with self.assertRaises(ValueError):
            queue.enqueue_details(str(uuid.uuid4()),[photo],item['title'],mode='manual_car',radar_id=key)
        with self.assertRaises(ValueError):
            queue.enqueue_details(key,[photo],item['title'],mode='recognition',radar_id=key)
        first=queue.enqueue_details(key,[photo],item['title'],mode='manual_car',radar_id=key)
        self.assertEqual(first['radar_id'],key)
        self.assertEqual(first,queue.enqueue_details(key,[photo],item['title'],mode='manual_car',radar_id=key))
        with self.assertRaises(store.InventoryConflict):
            queue.enqueue_details(key,[photo],'Kitoks modelis',mode='manual_car',radar_id=key)
        entry=next(j for j in queue.list_requests(key) if j['id']==key)
        self.assertEqual(entry['radar_id'],key)
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_inventory').fetchone()[0],0)
        draft={'name':item['title'],'description':'Sintetinė būklė','market':800,'quick':750,'kind':'car',
               'purchase_cost':500,'purchased_on':datetime.now(timezone.utc).date().isoformat(),'edit_revision':entry['edit_revision']}
        expense={'amount':'50.00','date':draft['purchased_on'],'note':'Sintetinės parvežimo išlaidos'}
        reviewed=queue.save_draft(key,{**draft,'initial_expense':expense})
        reopened=next(j for j in queue.list_requests(key) if j['id']==key)
        self.assertEqual(reopened['draft']['initial_expense'],{'amount_cents':5000,'date':expense['date'],'note':expense['note']})
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_inventory').fetchone()[0],0)
        reviewed=queue.save_draft(key,{**draft,'edit_revision':reviewed['edit_revision']})
        self.assertEqual(reviewed['draft']['initial_expense']['amount_cents'],5000)
        approval={**draft,'review_id':reviewed['review_id'],'edit_revision':reviewed['edit_revision']}
        self.assertEqual(radar.items('status=opportunities')['total'],1)
        with store.connection() as conn:
            generation=conn.execute('SELECT feed_revision FROM auto_parts_radar_config WHERE id=1').fetchone()[0]
        missing_cost={k:v for k,v in approval.items() if k not in ('purchase_cost','purchased_on')}
        with self.assertRaisesRegex(ValueError,'faktinę automobilio įsigijimo sumą'):
            store.approve_valuation(key,{**missing_cost,'initial_expense':expense})
        with self.assertRaisesRegex(ValueError,'registracija skirta automobiliui'):
            store.approve_valuation(key,{**approval,'kind':'part','initial_expense':expense})
        legacy={'name':draft['name'],'description':draft['description'],'market':800,'quick':750,
                'photo':photo,'photos':[photo],'kind':'car','status':'available','sources':[]}
        with self.assertRaisesRegex(store.InventoryConflict,'susietą juodraštį'):
            store.insert_item(legacy,key,reviewed['review_id'],reviewed['edit_revision'])
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_inventory').fetchone()[0],0)
        with self.assertRaises(store.InventoryConflict):
            store.approve_valuation(key,approval)
        with self.assertRaises(ValueError):
            store.approve_valuation(key,{**approval,'initial_expense':{**expense,'amount':'-50.00'}})
        approval['initial_expense']=expense
        self.assertFalse(store.approve_valuation(key,approval)['duplicate'])
        self.assertTrue(store.approve_valuation(key,approval)['duplicate'])
        with self.assertRaises(store.InventoryConflict):
            store.approve_valuation(key,{**approval,'initial_expense':{**expense,'amount':'60.00'}})
        from auto_parts_finance import load_item_financial_summary
        summary=load_item_financial_summary(key)
        self.assertEqual(summary['additional_cost_cents'],5000)
        self.assertEqual(summary['total_cost_cents'],55000)
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_cashbook').fetchone()[0],1)
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_cashbook_audit').fetchone()[0],1)
        self.assertEqual(radar.items('status=opportunities')['total'],0)
        self.assertEqual(radar.state()['counts']['opportunities'],0)
        self.assertEqual(radar.items()['items'][0]['status'],item['status'])
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT feed_revision FROM auto_parts_radar_config WHERE id=1').fetchone()[0],generation+1)
        with store.connection() as conn:
            rows=conn.execute('SELECT payload FROM auto_parts_inventory').fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][0]['radar_source_id'],key)
        self.assertNotIn('radar_source_id',public_item(dict(rows[0][0],id=key)))
        # The original seller advert must never become our external sale listing.
        import auto_parts_publication as publication
        with store.connection() as conn:
            revision=conn.execute('SELECT revision FROM auto_parts_inventory WHERE id=%s',(key,)).fetchone()[0]
        observation={'action':'link','confirm':True,'revision':revision,'url':item['url'],'price':750}
        with self.assertRaises(publication.PurchaseListingConflict):
            publication.record_manual_observation(key,observation)
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_external_listings WHERE inventory_id=%s AND external_id IS NOT NULL',(key,)).fetchone()[0],0)
        self.assertEqual(next(j for j in queue.list_requests(key) if j['id']==key)['status'],'completed')
        # Opening a different car must not bypass the purchase source guard.
        second=store.insert_item({**legacy,'name':'Kitas sintetinis automobilis'})
        with store.connection() as conn:
            second_revision=conn.execute('SELECT revision FROM auto_parts_inventory WHERE id=%s',(second,)).fetchone()[0]
        with self.assertRaises(publication.PurchaseListingConflict):
            publication.record_manual_observation(second,{**observation,'revision':second_revision,
                'url':'https://autoplius.lt/skelbimai/kita-antraste-123456789.html?utm_source=test'})
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_external_listings WHERE inventory_id=%s AND external_id IS NOT NULL',(second,)).fetchone()[0],0)
        # A distinct owner-reported sale URL is still accepted; no remote posting.
        state=publication.record_manual_observation(second,{**observation,'revision':second_revision,
            'url':'https://autoplius.lt/skelbimai/sintetinis-pardavimas-987654321.html'})
        self.assertEqual(state['listings'][0]['external_id'],'987654321')
        self.assertEqual(state['listings'][0]['status'],'owner_reported_active')

        # Finish the same vehicle lifecycle through the actual HTTP sale endpoint
        # and PostgreSQL ledger, with no external service calls.
        linked=publication.record_manual_observation(key,{**observation,
            'url':'https://autoplius.lt/skelbimai/sintetinis-musu-pardavimas-987654322.html'})
        self.assertEqual(linked['listings'][0]['status'],'owner_reported_active')
        self.assertIsNone(load_item_financial_summary(key)['margin_cents'])
        sell_path='/api/items/'+key+'/sell'
        sale={'revision':revision,'actual_price':'725.00'}
        with self.http() as call:
            self.assertEqual(call(sell_path,sale,authorized=False)[0],401)
            self.assertEqual(call(sell_path,sale,origin='https://foreign.example')[0],403)
            status,result,_=call(sell_path,sale)
            self.assertEqual(status,200)
            self.assertEqual(result['closure_intents'],'recorded_atomically')
            self.assertEqual(call(sell_path,sale)[0],409)
            state=call('/api/items/'+key+'/publications')[1]
            self.assertEqual(call('/api/items/'+key+'/publications',authorized=False)[0],401)
        self.assertEqual(state['listings'][0]['status'],'owner_reported_active')
        closures=[j for j in state['jobs'] if j['action']=='close']
        self.assertEqual(len(closures),1)
        self.assertEqual(closures[0]['status'],'blocked')
        self.assertFalse(any(j['action'] in ('publish','update') and j['status']=='blocked'
                             for j in state['jobs']))
        facts=load_item_financial_summary(key)
        self.assertEqual((facts['status'],facts['actual_sale_cents'],facts['total_cost_cents'],
                          facts['margin_cents']),('sold',72500,55000,17500))
        with store.connection() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM auto_parts_sale_audit WHERE item_id=%s',
                                          (key,)).fetchone()[0],1)
        self.assertEqual(radar.items('status=opportunities')['total'],0)

    def test_rejected_radar_draft_can_be_restored_without_inventory_or_duplicate(self):
        from PIL import Image
        from io import BytesIO
        import auto_parts_valuation_queue as queue
        item=radar.ingest_portal(listing(title="Testinis automobilis",price=500))["item"]
        key=item["id"]
        image=BytesIO(); Image.new("RGB",(64,64),"green").save(image,format="PNG")
        photo="/api/image/"+store.put_image(image.getvalue(),"image/png")
        initial=queue.enqueue_details(key,[photo],item["title"],mode="manual_car",radar_id=key)
        draft={"name":item["title"],"description":"Sintetinė būklė","market":800,"quick":750,
               "kind":"car","purchase_cost":500,"purchased_on":datetime.now(timezone.utc).date().isoformat(),
               "edit_revision":initial["edit_revision"]}
        expense={"amount":"50.00","date":draft["purchased_on"],"note":"Sintetinės išlaidos"}
        saved=queue.save_draft(key,{**draft,"initial_expense":expense})
        self.assertTrue(queue.reject(key,saved["edit_revision"]))
        rejected=next(j for j in queue.list_requests(key) if j["id"]==key)
        self.assertEqual(rejected["status"],"rejected")
        self.assertIsNone(rejected["draft"])
        route="/api/valuation-requests/"+key+"/restore-radar"
        data={"edit_revision":rejected["edit_revision"],"confirm":True}
        with self.http() as call:
            self.assertEqual(call(route,data,authorized=False)[0],401)
            self.assertEqual(call(route,data,origin="https://foreign.example")[0],403)
            self.assertEqual(call(route,{**data,"confirm":False})[0],400)
            self.assertEqual(call(route,data)[0],200)
            self.assertEqual(call(route,data)[0],409)
        restored=next(j for j in queue.list_requests(key) if j["id"]==key)
        self.assertEqual(restored["status"],"ready")
        self.assertEqual(restored["photos"],[photo])
        self.assertEqual(restored["radar_id"],key)
        self.assertEqual(restored["draft"]["purchase_cost_cents"],50000)
        self.assertEqual(restored["draft"]["initial_expense"]["amount_cents"],5000)
        self.assertNotIn("review_id",restored["draft"])
        self.assertTrue(queue.restore_radar(key,restored["edit_revision"])["duplicate"])
        with self.assertRaises(store.InventoryConflict):
            store.approve_valuation(key,{**draft,"review_id":saved["review_id"],
                "edit_revision":saved["edit_revision"],"initial_expense":expense})
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inventory").fetchone()[0],0)
        self.assertTrue(queue.reject(key,restored["edit_revision"]))
        rejected=next(j for j in queue.list_requests(key) if j["id"]==key)
        radar.update_item(key,{"revision":item["revision"],"status":"sold"})
        with self.assertRaises(store.InventoryConflict):
            queue.restore_radar(key,rejected["edit_revision"])
        self.assertEqual(next(j for j in queue.list_requests(key) if j["id"]==key)["status"],"rejected")

    def test_direct_group_alert_import_deduplicates_with_saved_group_and_preserves_sold(self):
        raw = listing(title="Testinis automobilis", price=500)
        with self.http() as call:
            self.assertEqual(call("/api/radar/portal", raw, authorized=False)[0], 401)
            self.assertEqual(call("/api/radar/portal", raw, origin="https://foreign.example")[0], 403)
            code, result, _ = call("/api/radar/portal", raw)
            self.assertEqual(code, 200)
            first = result["item"]
            self.assertIsNone(first["group"]["id"])
            self.assertEqual(first["group"]["url"], GROUP_URL)
            _, group = self.group()
            linked = radar.ingest(group["id"], raw)["item"]
            self.assertEqual(first["id"], linked["id"])
            self.assertEqual(linked["group"]["id"], group["id"])
            sold = radar.update_item(linked["id"], {"revision": linked["revision"], "status": "sold"})["item"]
            code, repeat, _ = call("/api/radar/portal", {**raw, "url": "https://m.facebook.com/groups/123456/permalink/0001/?ref=share"})
            self.assertEqual(code, 200)
            self.assertTrue(repeat["duplicate"])
            self.assertEqual(repeat["item"]["id"], first["id"])
            self.assertEqual(repeat["item"]["group"]["id"], group["id"])
            self.assertEqual(repeat["item"]["status"], "sold")
            self.assertEqual(repeat["item"]["revision"], sold["revision"])
            self.assertEqual(radar.items()["total"], 0)
            self.assertEqual(radar.items("status=sold")["total"], 1)
            self.assertFalse(call("/api/radar/state")[1]["notifications_active"])

    def test_disabled_group_is_not_bypassed_by_direct_import(self):
        self.group(enabled=False)
        self.assertEqual(radar.ingest_portal(listing())["reason"], "group_disabled")
        self.assertEqual(radar.items()["total"], 0)

    def test_disabled_group_blocks_new_but_allows_owner_to_correct_known_original(self):
        _, group = self.group()
        raw = listing(51, title="Testinis automobilis", price=400,
                      text="Tvarkingas", location="Klaipėda")
        item = radar.ingest(group["id"], raw)["item"]
        reviewed = radar.assess_item(item["id"], {
            "revision": item["revision"], "target_resale": 700, "resale": 550,
            "evidence_type": "buyer_offer", "evidence": "Sintetinis pasiūlymas",
            "comparable_urls": [], "review_confirmed": True})["item"]
        self.assertEqual(radar.items("status=opportunities")["total"], 1)
        radar.edit_group(group["id"], {"revision": radar.state()["revision"],
            "name": group["name"], "url": group["url"], "enabled": False})
        with self.http() as call:
            for endpoint, body in (("/api/radar/manual", {"group_id": group["id"], "listing": raw}),
                                   ("/api/radar/portal", raw)):
                code, repeat, _ = call(endpoint, body)
                self.assertEqual(code, 200)
                self.assertTrue(repeat["duplicate"])
                self.assertEqual(repeat["item"], reviewed)
            changed = dict(raw, text="Variklio gedimas")
            self.assertEqual(call("/api/radar/portal", changed, authorized=False)[0], 401)
            self.assertEqual(call("/api/radar/portal", changed, origin="https://foreign.example")[0], 403)
            code, correction, _ = call("/api/radar/portal", changed)
            self.assertEqual(code, 200)
            self.assertEqual(correction["reason"], "updated_disabled_group")
            self.assertTrue(correction["duplicate"])
            self.assertIsNone(correction["item"]["assessment"])
            self.assertEqual(radar.items("status=opportunities")["total"], 0)
            code, second, _ = call("/api/radar/manual", {"group_id": group["id"],
                "listing": dict(changed, price=350)})
            self.assertEqual(code, 200)
            self.assertEqual(second["reason"], "updated_disabled_group")
            self.assertEqual(second["item"]["id"], item["id"])
            self.assertEqual(second["item"]["price"], 350)
            for endpoint, body in (("/api/radar/manual", {"group_id": group["id"], "listing": listing(52)}),
                                   ("/api/radar/portal", listing(53))):
                code, blocked, _ = call(endpoint, body)
                self.assertEqual(code, 200)
                self.assertFalse(blocked["accepted"])
                self.assertEqual(blocked["reason"], "group_disabled")
            self.assertFalse(call("/api/radar/state")[1]["notifications_active"])
        self.assertEqual(radar.items()["total"], 1)
        with store.connection() as conn:
            payload = conn.execute("SELECT payload FROM auto_parts_radar_items WHERE id=%s",
                                   (item["id"],)).fetchone()[0]
        self.assertEqual(len(payload["assessment_history"]), 1)
        self.assertEqual(payload["assessment_history"][0]["assessment"]["target_resale"], 700)

    def test_confirmed_sold_portal_listing_archived_and_not_reopened_by_duplicate(self):
        raw = listing(url="https://autoplius.lt/skelbimai/test-car-12345678.html",
                      title="Testinis automobilis", price=500)
        item = radar.ingest_portal(raw)["item"]
        sold = radar.update_item(item["id"], {"revision": item["revision"], "status": "sold"})["item"]
        self.assertEqual(radar.items()["total"], 0)
        self.assertEqual(radar.items("status=sold")["items"][0]["id"], item["id"])
        self.assertEqual(radar.state()["counts"]["all"], 0)
        self.assertEqual(radar.state()["counts"]["sold"], 1)
        again = radar.ingest_portal({**raw, "price": 450})
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["item"]["status"], "sold")
        self.assertEqual(radar.items("order=price")["total"], 0)
        with self.assertRaises(radar.RadarConflict):
            radar.update_item(item["id"], {"revision": sold["revision"], "status": "new"})
        with self.assertRaises(radar.RadarError):
            radar.update_item(item["id"], {"revision": again["item"]["revision"], "status": "seen"})
        radar.update_item(item["id"], {"revision": again["item"]["revision"], "status": "new"})
        self.assertEqual(radar.items()["total"], 1)
        self.assertEqual(radar.items("status=sold")["total"], 0)

    def test_owner_status_revision_counts_and_original_text_remain_private(self):
        _, group = self.group()
        text = '<script>alert("synthetic")</script>'
        item = radar.ingest(group["id"], listing(title=text))["item"]
        with self.http() as call:
            for status in ("seen", "contacted", "dismissed", "new"):
                before = item["revision"]
                code, response, _ = call("/api/radar/items/" + item["id"], {"revision": before, "status": status})
                self.assertEqual(code, 200)
                item = response["item"]
                self.assertEqual(item["status"], status)
                self.assertEqual(item["revision"], before + 1)
                self.assertEqual(item["title"], text)
                self.assertEqual(call("/api/radar/state")[1]["counts"][status], 1)
                self.assertEqual(call("/api/radar/items/" + item["id"], {"revision": before, "status": status})[0], 409)
            before = item["revision"]
            code, response, _ = call("/api/radar/items/" + item["id"], {"revision": before, "status": "sold"})
            self.assertEqual(code, 200)
            item = response["item"]
            self.assertEqual(item["status"], "sold")
            self.assertEqual(item["revision"], before + 1)
            self.assertEqual(call("/api/radar/state")[1]["counts"]["sold"], 1)
            self.assertEqual(call("/api/radar/state")[1]["counts"]["all"], 0)
            self.assertEqual(call("/api/radar/items")[1]["total"], 0)
            self.assertEqual(call("/api/radar/items?status=sold")[1]["items"][0]["id"], item["id"])
            self.assertEqual(call("/api/radar/items/" + item["id"], {"revision": before, "status": "new"})[0], 409)
            self.assertEqual(call("/api/radar/items/" + item["id"], {"revision": item["revision"], "status": "seen"})[0], 400)
            self.assertEqual(call("/api/radar/items/" + str(uuid.uuid4()), {"revision": 1, "status": "seen"})[0], 404)
            self.assertEqual(call("/api/radar/items/" + item["id"], {"revision": item["revision"], "status": "seen"}, origin="https://foreign.example")[0], 403)
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inventory").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
