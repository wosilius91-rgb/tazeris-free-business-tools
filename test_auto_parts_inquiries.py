"""Website launch gates and inquiries; DB tests use only isolated local fixtures."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import http.client
import http.server
from io import BytesIO
import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import uuid

from PIL import Image

import auto_parts_inquiries as inquiries
import auto_parts_website as website
import auto_parts_storage as store


def fixture(**updates):
    result = {"request_id": str(uuid.uuid4()), "service": "buy", "name": "Testinis klientas",
              "phone": "+37061234567", "email": "", "vehicle": "TESTINIS automobilis",
              "place": "Izoliuotas testas", "notes": "Sintetinė užklausa, ne kliento duomenys.", "consent": True}
    result.update(updates)
    return result


def configuration(**updates):
    result = {"name": "AUTOVALTA", "phone": "+37061234567", "email": "",
              "operator_name": "Testinis veiklos vykdytojas", "territory": "Testinė teritorija",
              "transport_details": "", "services": {"buy": True, "transport": False, "parts": True}}
    result.update(updates)
    return result


def photo_fixture(color="navy", size=(12, 8), image_format="JPEG", **save_options):
    raw = BytesIO()
    Image.new("RGB", size, color).save(raw, image_format, **save_options)
    mime = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[image_format]
    return {"mime": mime, "data": base64.b64encode(raw.getvalue()).decode("ascii")}


class InquiryValidation(unittest.TestCase):
    def test_customer_contact_and_bounded_fields(self):
        key, value = inquiries.validate(fixture(phone="0 (612) 34-567", notes="Pirma eilutė\nAntra eilutė"))
        self.assertEqual(value["phone"], "+37061234567")
        self.assertEqual(len(key), 36)
        self.assertEqual(inquiries.phone_number("8 612 34567"), "+37061234567")
        self.assertEqual(inquiries.phone_number("37061234567"), "+37061234567")
        _, value = inquiries.validate(fixture(phone="", email="test@EXAMPLE.LT"))
        self.assertEqual(value["email"], "test@example.lt")
        for update in ({"phone": "", "email": ""}, {"consent": False}, {"consent": 1},
                       {"name": "A"}, {"name": "A\nB"}, {"notes": "x" * 1001},
                       {"email": "bad@@example.lt"}, {"email": "x@-host.lt"},
                       {"phone": "+37061234567<script>"}, {"vehicle": ""},
                       {"place": " "}, {"service": "unknown"}, {"website": "bot.test"},
                       {"mode": "public"}, {"request_id": "0" * 36}):
            with self.subTest(update=update), self.assertRaises(inquiries.InquiryError):
                inquiries.validate(fixture(**update))

    def test_item_reference_cannot_be_forged_into_other_service(self):
        key = str(uuid.uuid4())
        _, value = inquiries.validate(fixture(service="parts", item_id=key))
        self.assertEqual(value["item_id"], key)
        with self.assertRaises(inquiries.InquiryError):
            inquiries.validate(fixture(service="transport", item_id=key))

    def test_complete_inventory_name_fits_linked_inquiry_without_truncation(self):
        item_id = str(uuid.uuid4())
        name = "Testinė detalė " + "Ž" * (200 - len("Testinė detalė "))
        _, payload = inquiries.validate(fixture(service="parts", item_id=item_id, vehicle=name))
        self.assertEqual(len(payload["vehicle"]), 200)
        self.assertEqual(payload["vehicle"], name)
        self.assertEqual(payload["item_id"], item_id)
        with self.assertRaises(inquiries.InquiryError):
            inquiries.validate(fixture(service="parts", item_id=item_id, vehicle=name + "X"))

    def test_attachment_count_byte_limits_and_encoded_format(self):
        photo = photo_fixture()
        self.assertEqual(len(inquiries.decode_photos([photo] * 3)), 3)
        for value in (None, {}, [photo] * 4, [{"mime": [], "data": "AA=="}],
                      [dict(photo, filename="untrusted")], [dict(photo, mime="image/svg+xml")],
                      [dict(photo, data="")], [dict(photo, data="not base64!")],
                      [dict(photo, data=base64.b64encode(b"x" * (inquiries.MAX_PHOTO_BYTES + 1)).decode())]):
            with self.subTest(case=type(value).__name__), self.assertRaises(inquiries.InquiryError):
                inquiries.decode_photos(value)
        # Images are not returned among the normalized customer text fields.
        _, payload = inquiries.validate(fixture(photos=[photo]))
        self.assertNotIn("photos", payload)

    def test_attachments_verify_type_dimensions_corruption_and_animation(self):
        png = photo_fixture(image_format="PNG")
        animated = BytesIO()
        Image.new("RGB", (12, 8), "blue").save(animated, "PNG", save_all=True,
                                               append_images=[Image.new("RGB", (12, 8), "red")], duration=100, loop=0)
        invalid = [dict(png, mime="image/jpeg"), photo_fixture(size=(1601, 8)),
                   {"mime": "image/jpeg", "data": base64.b64encode(b"not an image").decode()},
                   {"mime": "image/png", "data": base64.b64encode(animated.getvalue()).decode()}]
        for photo in invalid:
            with self.subTest(mime=photo["mime"]), self.assertRaises(inquiries.InquiryError):
                inquiries.prepare_photos(inquiries.decode_photos([photo]))

    def test_attachment_orientation_and_metadata_removed(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = "PRIVATE SYNTHETIC METADATA"
        photo = photo_fixture(exif=exif)
        result = inquiries.prepare_photos(inquiries.decode_photos([photo]))[0]
        self.assertEqual(result["mime"], "image/jpeg")
        self.assertEqual(result["id"], hashlib.sha256(result["data"]).hexdigest())
        self.assertEqual(result["path"], "/api/image/" + result["id"])
        self.assertLessEqual(len(result["data"]), inquiries.MAX_PHOTO_BYTES)
        self.assertNotIn(b"PRIVATE SYNTHETIC METADATA", result["data"])
        with Image.open(BytesIO(result["data"])) as image:
            self.assertEqual(image.size, (8, 12))
            self.assertFalse(image.getexif())
            self.assertNotIn("icc_profile", image.info)
        transparent = BytesIO()
        Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(transparent, "PNG")
        result = inquiries.prepare_photos(inquiries.decode_photos([
            {"mime": "image/png", "data": base64.b64encode(transparent.getvalue()).decode()}]))[0]
        with Image.open(BytesIO(result["data"])) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))


class WebsiteLaunchGates(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0",
                                          "AUTO_PARTS_SESSION_SECRET": "i" * 48,
                                          "AUTO_PARTS_PUBLIC_ORIGIN": "https://tazeris-auto-parts.onrender.com"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_default_private_does_not_touch_database_for_public_gate(self):
        with patch.object(website.settings, "read", side_effect=AssertionError("must not read")):
            self.assertFalse(website.public_enabled())

    def test_config_excludes_finances_and_private_mode_is_functional(self):
        raw = configuration(phone="+37060000000", purchase_budget_cents=100000, secret="never return")
        with patch.object(website.settings, "read", return_value=raw), patch.object(website, "_database_ready"):
            value = website.config()
        self.assertEqual(value["mode"], "private")
        self.assertTrue(value["accepting_inquiries"])
        self.assertEqual(value["phone"], "")
        self.assertNotIn("purchase_budget_cents", value)
        self.assertNotIn("secret", value)
        self.assertEqual(value["inquiry_photos"], {"max_count": 3, "max_bytes": 1048576, "max_dimension": 1600})

    def test_launch_requires_every_condition_and_https(self):
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), patch.object(website, "_database_ready"):
            self.assertTrue(website.public_enabled(configuration()))
            for change in ({"phone": "+37060000000"}, {"phone": "", "email": "info@example.com"},
                           {"operator_name": ""}, {"services": {"buy": False, "parts": False, "transport": False}},
                           {"services": {"buy": True, "parts": True, "transport": True}}):
                with self.subTest(change=change):
                    self.assertFalse(website.public_enabled(configuration(**change)))
            self.assertTrue(website.public_enabled(configuration(
                services={"buy": True, "parts": True, "transport": True}, transport_details="Testinis tralas")))
            for origin in ("http://localhost:8000", "https://localhost", "https://127.0.0.1", "https://192.168.1.2"):
                with self.subTest(origin=origin), patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": origin}):
                    self.assertFalse(website.public_enabled(configuration()))
            with patch.dict(os.environ, {"AUTO_PARTS_SESSION_SECRET": ""}):
                self.assertFalse(website.public_enabled(configuration()))
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), \
             patch.object(website.settings, "read", return_value=configuration()), \
             patch.object(website, "_database_ready", side_effect=RuntimeError("fixture unavailable")):
            self.assertFalse(website.public_enabled())
            ready = website.readiness()
            self.assertFalse(ready["ready"])
            self.assertFalse(next(x for x in ready["checks"] if x["key"] == "database")["ready"])

    def test_email_alone_cannot_enable_public_website(self):
        raw = configuration(phone="", email="test@fixture.lt")
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), \
             patch.object(website.settings, "read", return_value=raw), \
             patch.object(website, "_database_ready"):
            self.assertFalse(website.public_enabled())
            self.assertEqual(website.config()["mode"], "private")
            self.assertFalse(website.readiness()["public_enabled"])
            self.assertFalse(next(x for x in website.readiness()["checks"] if x["key"] == "contact")["ready"])

    def test_inactive_transport_details_stay_private(self):
        raw = configuration(transport_details="Testinis privatus tralo aprašymas")
        with patch.object(website.settings, "read", return_value=raw), patch.object(website, "_database_ready"):
            self.assertEqual(website.config()["transport_details"], raw["transport_details"])
            with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}):
                result = website.config()
                self.assertEqual(result["mode"], "public")
                self.assertEqual(result["transport_details"], "")
                self.assertFalse(result["services"]["transport"])

    def test_readiness_keeps_private_mode_separate(self):
        with patch.object(website.settings, "read", return_value=configuration()), patch.object(website, "_database_ready"):
            result = website.readiness()
        self.assertTrue(result["ready"])
        self.assertFalse(result["public_enabled"])
        self.assertTrue(all(x["ready"] for x in result["checks"]))

    def test_catalogue_and_public_images_exclude_drafts_and_hidden_or_old_stock(self):
        photo = "/api/image/" + "a" * 64
        valid = {"id": str(uuid.uuid4()), "name": "TESTINĖ detalė", "quick": 10,
                 "market": 15, "purchase_cost_cents": 300, "status": "available", "photo": photo, "photos": [photo]}
        fixtures = [valid, dict(valid, id=str(uuid.uuid4()), website_visible=False),
                    dict(valid, status="draft"), dict(valid, status="sold", sold_at="bad date"),
                    dict(valid, status="sold", sold_at=(datetime.now(timezone.utc) - timedelta(days=80)).isoformat())]
        with patch.object(store, "initialize") as initialize, patch.object(store, "list_items", return_value=fixtures):
            result = website.catalog()
        initialize.assert_called_once_with()
        self.assertEqual(len(result["items"]), 1)
        self.assertNotIn("market", result["items"][0])
        self.assertNotIn("purchase_cost_cents", result["items"][0])
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), \
             patch.object(website, "config", return_value={"mode": "public", "services": {"parts": True}}), \
             patch("auto_parts_api.image_references", return_value=fixtures[1:]):
            self.assertFalse(website.public_image_allowed(photo))
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), \
             patch.object(website, "config", return_value={"mode": "public", "services": {"parts": True}}), \
             patch("auto_parts_api.image_references", return_value=[valid]):
            self.assertTrue(website.public_image_allowed(photo))
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), \
             patch.object(website, "config", return_value={"mode": "public", "services": {"parts": False}}):
            self.assertFalse(website.public_image_allowed(photo))


class MemoryHandler:
    def __init__(self, path, *, method="GET", data=None, headers=None):
        self.path, self.command = path, method
        raw = json.dumps(data).encode() if data is not None else b""
        self.headers = {"Content-Type": "application/json", "Content-Length": str(len(raw)), **(headers or {})}
        self.rfile, self.wfile = BytesIO(raw), BytesIO()
        self.client_address = ("fixture-local", 0)
        self.status = None

    def send_response(self, status):
        self.status = status

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass


class WebsiteHttpAuthorization(unittest.TestCase):
    def test_private_gate_and_admin_registry_cannot_be_bypassed(self):
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}), patch("auto_parts_api.admin", return_value=False):
            for path in ("/api/website/config", "/api/website/items", "/api/inquiries", "/api/website/readiness"):
                with self.subTest(path=path):
                    h = MemoryHandler(path)
                    self.assertTrue(website.handle(h))
                    self.assertEqual(h.status, 401)
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), patch("auto_parts_api.admin", return_value=False):
            h = MemoryHandler("/api/inquiries")
            website.handle(h)
            self.assertEqual(h.status, 401)
            h = MemoryHandler("/api/website/config")
            with patch.object(website, "config", return_value={"mode": "private"}):
                website.handle(h)
            self.assertEqual(h.status, 401)

    def test_mutations_require_same_origin_even_for_admin(self):
        with patch("auto_parts_api.admin", return_value=True), patch("auto_parts_origin.valid_origin", return_value=False):
            for path in ("/api/website/inquiries", "/api/inquiries/" + str(uuid.uuid4())):
                h = MemoryHandler(path, method="POST", data=fixture())
                website.handle(h)
                self.assertEqual(h.status, 403)

    def test_attachment_request_limit_is_checked_before_read_or_storage(self):
        current = {"mode": "private", "services": {"buy": True}}
        with patch("auto_parts_api.admin", return_value=True), \
             patch("auto_parts_origin.valid_origin", return_value=True), \
             patch.object(website, "config", return_value=current), \
             patch.object(inquiries, "create") as create:
            h = MemoryHandler("/api/website/inquiries", method="POST", data=fixture(),
                              headers={"Content-Length": str(inquiries.MAX_REQUEST_BYTES + 1)})
            website.handle(h)
            self.assertEqual(h.status, 413)
            self.assertEqual(h.rfile.tell(), 0)
            create.assert_not_called()
            data = fixture(photos=[photo_fixture(size=(1600, 1600))])
            h = MemoryHandler("/api/website/inquiries", method="POST", data=data)
            self.assertGreater(int(h.headers["Content-Length"]), 16384)
            create.return_value = {"ok": True, "duplicate": False, "reference": "AV-FIXTURE"}
            website.handle(h)
            self.assertEqual(h.status, 201)
            self.assertEqual(create.call_args.args[0], data)


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated test database not configured")
class InquiryPostgres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
            raise RuntimeError("Refusing non-local or non-test database")
        cls.env = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": url, "AUTO_PARTS_SESSION_SECRET": "i" * 48,
                                         "AUTO_PARTS_WEBSITE_PUBLIC": "0",
                                         "AUTO_PARTS_PUBLIC_ORIGIN": "https://tazeris-auto-parts.onrender.com"})
        cls.env.start()
        cls.addClassCleanup(cls.env.stop)
        store.initialize()
        with store.connection() as conn:
            inquiries.initialize(conn)

    def setUp(self):
        self.keys, self.item_keys, self.photo_keys = [], [], []
        self.peer = "isolated-fixture-" + uuid.uuid4().hex

    def tearDown(self):
        with store.connection() as conn:
            if self.keys:
                conn.execute("DELETE FROM auto_parts_inquiries WHERE id=ANY(%s::uuid[])", (self.keys,))
            if self.item_keys:
                conn.execute("DELETE FROM auto_parts_inventory WHERE id=ANY(%s::uuid[])", (self.item_keys,))
            if self.photo_keys:
                conn.execute("DELETE FROM auto_parts_images WHERE id=ANY(%s)", (self.photo_keys,))

    def data(self, **updates):
        result = fixture(**updates)
        self.keys.append(result["request_id"])
        return result

    def photo(self):
        value = photo_fixture(color="#" + uuid.uuid4().hex[:6], size=(19, 13))
        prepared = inquiries.prepare_photos(inquiries.decode_photos([value]))[0]
        self.photo_keys.append(prepared["id"])
        return value, prepared

    def test_attachment_persistence_deduplication_retry_and_changed_photo_conflict(self):
        first, prepared_first = self.photo()
        second, prepared_second = self.photo()
        data = self.data(photos=[first, first, second])
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda _: inquiries.create(data), range(2)))
        self.assertEqual(sum(r["duplicate"] for r in receipts), 1)
        expected = [prepared_first["path"], prepared_first["path"], prepared_second["path"]]
        row = next(x for x in inquiries.list_requests()["inquiries"] if x["id"] == data["request_id"])
        self.assertEqual(row["photos"], expected)
        self.assertNotIn(first["data"], json.dumps(row))
        self.assertNotIn(second["data"], json.dumps(row))
        with store.connection() as conn:
            payload = conn.execute("SELECT payload FROM auto_parts_inquiries WHERE id=%s", (data["request_id"],)).fetchone()[0]
            self.assertEqual(payload["photo_paths"], expected)
            self.assertNotIn("photos", payload)
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_images WHERE id=ANY(%s)", (self.photo_keys,)).fetchone()[0], 2)
        self.assertEqual(store.get_image(prepared_first["id"]), ("image/jpeg", prepared_first["data"]))
        with patch.object(inquiries, "prepare_photos", side_effect=AssertionError("retry must not process again")):
            self.assertTrue(inquiries.create(data)["duplicate"])
        for changed in ([], [first], [second, first, first]):
            with self.subTest(count=len(changed)), self.assertRaises(inquiries.InquiryConflict):
                inquiries.create(dict(data, photos=changed))
        updated = inquiries.update_status(row["id"], {"status": "contacted", "revision": 1})["inquiry"]
        self.assertEqual(updated["photos"], expected)

    def test_attachment_failures_leave_no_inquiry_or_orphan_image(self):
        photo, prepared = self.photo()
        bad = {"mime": "image/jpeg", "data": base64.b64encode(b"damaged fixture").decode()}
        invalid = self.data(photos=[photo, bad])
        with self.assertRaises(inquiries.InquiryError):
            inquiries.create(invalid)
        self.assertIsNone(store.get_image(prepared["id"]))
        original_dumps = json.dumps

        def fail_inquiry_insert(value, **kwargs):
            if isinstance(value, dict) and "photo_paths" in value:
                raise RuntimeError("synthetic failure after image insert")
            return original_dumps(value, **kwargs)

        valid = self.data(photos=[photo])
        with patch.object(inquiries.json, "dumps", side_effect=fail_inquiry_insert), self.assertRaises(RuntimeError):
            inquiries.create(valid)
        self.assertIsNone(store.get_image(prepared["id"]))
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inquiries WHERE id=ANY(%s::uuid[])", (self.keys,)).fetchone()[0], 0)

    def test_no_photo_idempotency_digest_remains_backward_compatible(self):
        data = self.data()
        inquiries.create(data)
        _, payload = inquiries.validate(data)
        expected = hashlib.sha256(json.dumps({"payload": payload, "mode": "private"},
                                            ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with store.connection() as conn:
            digest = conn.execute("SELECT payload_hash FROM auto_parts_inquiries WHERE id=%s", (data["request_id"],)).fetchone()[0]
        self.assertEqual(digest, expected)
        self.assertTrue(inquiries.create(dict(data, photos=[]))["duplicate"])

    def test_durable_idempotency_concurrent_retry_and_revision_control(self):
        data = self.data()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: inquiries.create(data), range(2)))
        self.assertEqual(sum(r["duplicate"] for r in results), 1)
        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual(results[0]["reference"], results[1]["reference"])
        with self.assertRaises(inquiries.InquiryConflict):
            inquiries.create(dict(data, notes="Different payload"))
        with self.assertRaises(inquiries.InquiryConflict):
            inquiries.create(data, mode="public", client_address=self.peer, config=configuration())
        row = next(x for x in inquiries.list_requests()["inquiries"] if x["id"] == data["request_id"])
        self.assertEqual((row["mode"], row["source"], row["status"], row["revision"]), ("private", "private_internal", "new", 1))
        updated = inquiries.update_status(row["id"], {"status": "contacted", "revision": 1})["inquiry"]
        self.assertEqual((updated["status"], updated["revision"]), ("contacted", 2))
        with self.assertRaises(inquiries.InquiryConflict):
            inquiries.update_status(row["id"], {"status": "done", "revision": 1})
        self.assertEqual(inquiries.create(data)["reference"], row["reference"])

    def test_simultaneous_first_schema_creation_and_retry(self):
        # A separate, disposable schema exercises true first-run DDL without
        # dropping another test's tables or fixtures in the shared test DB.
        from psycopg import sql
        schema = "inquiry_fixture_" + uuid.uuid4().hex
        url = os.environ["AUTO_PARTS_DATABASE_URL"]
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            separator = "&" if "?" in url else "?"
            scoped = url + separator + "options=-csearch_path%3D" + schema
            data = fixture()
            with patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": scoped}):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(lambda _: inquiries.create(data), range(2)))
                self.assertEqual(sum(r["duplicate"] for r in results), 1)
                self.assertEqual(len(inquiries.list_requests()["inquiries"]), 1)
        finally:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def test_item_availability_and_retry_after_sale(self):
        key = str(uuid.uuid4())
        self.item_keys.append(key)
        data = self.data(service="parts", item_id=key)
        with self.assertRaises(inquiries.InquiryNotFound):
            inquiries.create(data)
        with store.connection() as conn:
            conn.execute("INSERT INTO auto_parts_inventory (id,payload) VALUES (%s,%s::jsonb)",
                         (key, json.dumps({"status": "available", "name": "TESTINĖ detalė", "quick": 12})))
        receipt = inquiries.create(data)
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_inventory SET payload=payload || '{\"status\":\"sold\"}'::jsonb WHERE id=%s", (key,))
        self.assertTrue(inquiries.create(data)["duplicate"])
        self.assertEqual(inquiries.create(data)["reference"], receipt["reference"])
        with self.assertRaises(inquiries.InquiryConflict):
            inquiries.create(self.data(service="parts", item_id=key))
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_inventory SET payload=payload || '{\"status\":\"available\",\"website_visible\":false}'::jsonb WHERE id=%s", (key,))
        with self.assertRaises(inquiries.InquiryConflict):
            inquiries.create(self.data(service="parts", item_id=key))

    def test_public_service_gate_contact_limit_and_exact_retry(self):
        # An email-only synthetic contact isolates the throttle from other tests.
        email = uuid.uuid4().hex + "@example.lt"
        values = [self.data(phone="", email=email) for _ in range(6)]
        for data in values[:5]:
            result = inquiries.create(data, mode="public", client_address=self.peer, config=configuration())
            self.assertEqual(result["mode"], "public")
        with self.assertRaises(inquiries.RateLimited):
            inquiries.create(values[5], mode="public", client_address=self.peer, config=configuration())
        # A throttled request must not decode image pixels or create files.
        with patch.object(inquiries, "prepare_photos", side_effect=AssertionError("must throttle first")), \
             self.assertRaises(inquiries.RateLimited):
            inquiries.create(dict(values[5], photos=[photo_fixture()]), mode="public",
                             client_address=self.peer, config=configuration())
        self.assertTrue(inquiries.create(values[0], mode="public", client_address=self.peer, config=configuration())["duplicate"])
        with self.assertRaises(inquiries.InquiryConflict):
            inquiries.create(self.data(service="transport"), mode="public", client_address=self.peer, config=configuration())
        self.assertEqual(inquiries.create(self.data(service="transport"))["mode"], "private")

    def test_shared_proxy_ceiling_does_not_use_single_customer_limit(self):
        fingerprint = inquiries._fingerprint("peer:" + self.peer)
        with store.connection() as conn:
            conn.execute("""INSERT INTO auto_parts_inquiry_throttle (bucket,fingerprint,attempts)
                VALUES (floor(extract(epoch from now()) / 900)::bigint,%s,119)""", (fingerprint,))
        first = self.data(phone="", email=uuid.uuid4().hex + "@example.lt")
        self.assertTrue(inquiries.create(first, mode="public", client_address=self.peer, config=configuration())["ok"])
        next_request = self.data(phone="", email=uuid.uuid4().hex + "@example.lt")
        with self.assertRaises(inquiries.RateLimited):
            inquiries.create(next_request, mode="public", client_address=self.peer, config=configuration())
        self.assertTrue(inquiries.create(first, mode="public", client_address=self.peer, config=configuration())["duplicate"])

    def test_filters_pagination_and_literal_search(self):
        marker = "TEST" + uuid.uuid4().hex
        for service in ("buy", "parts", "parts"):
            inquiries.create(self.data(service=service, name=marker, vehicle="Modelis %_ specialus"))
        result = inquiries.list_requests(service="parts", q=marker, limit=1)
        self.assertEqual(len(result["inquiries"]), 1)
        self.assertTrue(result["has_more"])
        self.assertEqual(result["next_offset"], 1)
        following = inquiries.list_requests(service="parts", q=marker, limit=1, offset=1)
        self.assertNotEqual(result["inquiries"][0]["id"], following["inquiries"][0]["id"])
        self.assertFalse(following["has_more"])
        self.assertEqual(len(inquiries.list_requests(q="%_ specialus")["inquiries"]), 3)
        self.assertEqual(inquiries.list_requests(q="' OR 1=1 --")["inquiries"], [])
        self.assertEqual(inquiries.list_requests(mode="public", q=marker)["inquiries"], [])

    def test_real_handler_public_site_keeps_owner_data_and_photos_private(self):
        # The real handler, auth, settings, storage, and origin validation run
        # unchanged. HTTP stays on loopback; the configured application origin
        # is HTTPS, as it is when deployed behind a TLS reverse proxy.
        from PIL import Image
        from psycopg import sql
        import auto_parts_api as api
        import auto_parts_auth as auth
        import auto_parts_settings as settings
        from auto_parts_server import Handler

        schema = "website_fixture_" + uuid.uuid4().hex
        database_url = os.environ["AUTO_PARTS_DATABASE_URL"]
        origin = "https://autovalta-fixture.example"
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            separator = "&" if "?" in database_url else "?"
            scoped = database_url + separator + "options=-csearch_path%3D" + schema
            with patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": scoped,
                                         "AUTO_PARTS_PUBLIC_ORIGIN": origin,
                                         "AUTO_PARTS_WEBSITE_PUBLIC": "1"}):
                store.initialize()
                settings.save(dict(configuration(), purchase_budget=1000, revision=0))
                photos = []
                for color in ("blue", "red"):
                    raw = BytesIO()
                    Image.new("RGB", (12, 12), color).save(raw, "PNG")
                    image_bytes = raw.getvalue()
                    photos.append(("/api/image/" + store.put_image(image_bytes, "image/png"), image_bytes))
                item_id = str(uuid.uuid4())
                stock = {"name": "TESTINĖ vieša detalė", "description": "Izoliuotas testinis skelbimas",
                         "quick": 12, "market": 20, "purchase_cost_cents": 700,
                         "sources": [{"private_fixture": True}], "status": "available", "kind": "part",
                         "photo": photos[0][0], "photos": [photos[0][0]]}
                with store.connection() as conn:
                    conn.execute("INSERT INTO auto_parts_inventory (id,payload) VALUES (%s,%s::jsonb)",
                                 (item_id, json.dumps(stock)))
                token = auth.issue_session()
                api.register_session(token)
                owner_cookie = "auto_parts_session=" + token
                server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def call(path, data=None, *, owner=False, request_origin=origin, extra_headers=None):
                        headers = {"Host": urlparse(origin).netloc, **(extra_headers or {})}
                        if owner:
                            headers["Cookie"] = owner_cookie
                        if data is not None:
                            headers["Content-Type"] = "application/json"
                            if request_origin is not None:
                                headers["Origin"] = request_origin
                        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                        try:
                            client.request("POST" if data is not None else "GET", path,
                                           body=json.dumps(data) if data is not None else None, headers=headers)
                            response = client.getresponse()
                            return response.status, response.read(), dict(response.getheaders())
                        finally:
                            client.close()

                    status, page, headers = call("/")
                    self.assertEqual(status, 200)
                    self.assertIn(b'id="inquiry"', page)
                    self.assertNotIn(b'id="sharedAdmin"', page)
                    self.assertIn(('rel="canonical" href="' + origin + '/"').encode(), page)
                    self.assertEqual(headers["X-Robots-Tag"], "index, follow")
                    for path in ("/svetaine/dalys", "/svetaine/kontaktai"):
                        self.assertEqual(call(path)[0], 200)
                    status, raw, _ = call("/api/website/config")
                    self.assertEqual(status, 200)
                    config = json.loads(raw)
                    self.assertEqual(config["mode"], "public")
                    self.assertTrue(config["accepting_inquiries"])
                    self.assertNotIn("purchase_budget_cents", config)
                    status, raw, _ = call("/api/website/items")
                    self.assertEqual(status, 200)
                    catalogue = json.loads(raw)["items"]
                    self.assertEqual(len(catalogue), 1)
                    self.assertEqual((catalogue[0]["id"], catalogue[0]["quick"]), (item_id, 12))
                    self.assertFalse({"market", "purchase_cost_cents", "sources"} & catalogue[0].keys())
                    status, photo_bytes, photo_headers = call(photos[0][0])
                    self.assertEqual((status, photo_headers["Content-Type"]), (200, "image/webp"))
                    self.assertNotEqual(photo_bytes, photos[0][1])
                    with Image.open(BytesIO(photo_bytes)) as public_photo:
                        self.assertEqual(public_photo.size, (12, 12))
                        self.assertFalse(public_photo.getexif())
                    self.assertEqual(call(photos[0][0], owner=True)[:2], (200, photos[0][1]))
                    self.assertEqual(call(photos[1][0])[0], 404)
                    self.assertEqual(call(photos[1][0], owner=True)[:2], (200, photos[1][1]))

                    attached_photo = photo_fixture(color="green", image_format="PNG")
                    data = fixture(service="parts", item_id=item_id, phone="",
                                   email=uuid.uuid4().hex + "@example.lt", photos=[attached_photo])
                    for untrusted in ("https://untrusted.example", None):
                        status, _, _ = call("/api/website/inquiries", data,
                                            request_origin=untrusted,
                                            extra_headers={"X-Forwarded-Host": urlparse(origin).netloc})
                        self.assertEqual(status, 403)
                    status, raw, _ = call("/api/website/inquiries", data)
                    self.assertEqual(status, 201)
                    receipt = json.loads(raw)
                    self.assertEqual(receipt["mode"], "public")
                    self.assertTrue(receipt["ok"])
                    status, raw, _ = call("/api/website/inquiries", data)
                    self.assertEqual(status, 200)
                    self.assertTrue(json.loads(raw)["duplicate"])

                    for path in ("/api/inquiries", "/api/backup"):
                        self.assertEqual(call(path)[0], 401)
                    status, raw, _ = call("/api/items")
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw), {"items": []})
                    self.assertEqual(call("/api/inquiries/" + receipt["id"],
                                          {"status": "done", "revision": 1})[0], 401)
                    status, raw, _ = call("/api/inquiries", owner=True)
                    self.assertEqual(status, 200)
                    rows = json.loads(raw)["inquiries"]
                    self.assertEqual(len(rows), 1)
                    self.assertEqual((rows[0]["id"], rows[0]["source"], rows[0]["email"]),
                                     (receipt["id"], "public_customer", data["email"]))
                    self.assertEqual(len(rows[0]["photos"]), 1)
                    inquiry_photo = rows[0]["photos"][0]
                    self.assertNotIn(attached_photo["data"], raw.decode())
                    self.assertEqual(call(inquiry_photo)[0], 404)
                    status, photo_bytes, photo_headers = call(inquiry_photo, owner=True)
                    self.assertEqual(status, 200)
                    self.assertEqual(photo_headers["Content-Type"], "image/jpeg")
                    with Image.open(BytesIO(photo_bytes)) as image:
                        self.assertEqual(image.size, (12, 8))
                        self.assertFalse(image.getexif())
                    self.assertNotIn(inquiry_photo, json.dumps(catalogue))
                    status, raw, _ = call("/api/items", owner=True)
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(raw)["items"][0]["purchase_cost_cents"], 700)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=3)
        finally:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def test_real_http_receipt_and_private_admin_readback(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                website.handle(self)

            def do_POST(self):
                website.handle(self)

            def log_message(self, *args):
                pass

        with patch("auto_parts_api.admin", side_effect=lambda h: h.headers.get("X-Fixture-Admin") == "yes"), \
             patch.object(website.settings, "read", return_value=configuration()):
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def call(path, data=None, admin=False):
                    headers = {"Origin": "https://tazeris-auto-parts.onrender.com", "Content-Type": "application/json"}
                    if admin:
                        headers["X-Fixture-Admin"] = "yes"
                    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                    try:
                        client.request("POST" if data is not None else "GET", path,
                                       body=json.dumps(data) if data is not None else None, headers=headers)
                        response = client.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        client.close()
                self.assertEqual(call("/api/website/config")[0], 401)
                self.assertEqual(call("/api/website/readiness")[0], 401)
                self.assertEqual(call("/api/website/config", admin=True)[1]["mode"], "private")
                data = self.data()
                status, result = call("/api/website/inquiries", data, True)
                self.assertEqual(status, 201)
                self.assertTrue(result["ok"])
                self.assertEqual(call("/api/website/inquiries", data, True)[0], 200)
                self.assertEqual(call("/api/inquiries")[0], 401)
                row = next(x for x in call("/api/inquiries", admin=True)[1]["inquiries"] if x["id"] == result["id"])
                self.assertEqual(row["name"], data["name"])
                self.assertEqual(row["source"], "private_internal")
                with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}):
                    self.assertEqual(call("/api/website/config")[1]["mode"], "public")
                    data = self.data(phone="", email=uuid.uuid4().hex + "@example.lt")
                    status, result = call("/api/website/inquiries", data)
                    self.assertEqual(status, 201)
                    self.assertEqual(result["mode"], "public")
                    self.assertEqual(call("/api/inquiries")[0], 401)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
