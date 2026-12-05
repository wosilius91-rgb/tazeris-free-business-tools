"""Customer instructions remain literal, private when inactive, and persistent."""
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import uuid

import auto_parts_settings as settings
import auto_parts_storage as store
import auto_parts_website as website


def configured(**changes):
    value = {"name": "AUTOVALTA", "phone": "+37061234567", "email": "",
             "operator_name": "Testinis vykdytojas", "territory": "Testinė teritorija",
             "purchase_budget": "1000", "revision": 0,
             "services": {"buy": True, "transport": False, "parts": True}}
    value.update(changes)
    return value


class CustomerInformationTests(unittest.TestCase):
    def test_customer_text_accepts_paragraphs_and_rejects_bad_types_controls_and_size(self):
        value = settings.validate(configured(pickup_details="  Testinė vieta.\r\nAntra eilutė.  "))
        self.assertEqual(value["pickup_details"], "Testinė vieta.\nAntra eilutė.")
        self.assertNotIn("delivery_details", settings.validate(configured()))
        for field in settings.CUSTOMER_TEXT_FIELDS:
            for bad in (None, {}, ["x"], 10, True, "x" * 1001, "x\x00y", "x\x1by", "x\x7fy"):
                with self.subTest(field=field, bad=type(bad).__name__), self.assertRaises(ValueError):
                    settings.validate(configured(**{field: bad}))

    def test_public_configuration_never_leaks_inactive_service_details(self):
        raw = configured(buy_details="Private buying draft", pickup_details="Private pickup draft",
                         delivery_details="Private delivery draft", payment_details="Private payment draft",
                         transport_details="Public fixture tow truck",
                         services={"buy": False, "parts": False, "transport": True})
        env = {"AUTO_PARTS_WEBSITE_PUBLIC": "1", "AUTO_PARTS_SESSION_SECRET": "fixture-" * 8,
               "AUTO_PARTS_PUBLIC_ORIGIN": "https://autovalta-fixture.example"}
        with patch.dict(os.environ, env), patch.object(settings, "read", return_value=raw), \
             patch.object(website, "_database_ready"):
            public = website.config()
            self.assertEqual(public["mode"], "public")
            for field in settings.CUSTOMER_TEXT_FIELDS:
                self.assertEqual(public[field], "")
            self.assertEqual(public["transport_details"], raw["transport_details"])
            with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "0"}):
                private = website.config()
                for field in settings.CUSTOMER_TEXT_FIELDS:
                    self.assertEqual(private[field], raw[field])

    def test_readiness_distinguishes_required_territory_from_optional_service_copy(self):
        env = {"AUTO_PARTS_WEBSITE_PUBLIC": "0", "AUTO_PARTS_SESSION_SECRET": "fixture-" * 8,
               "AUTO_PARTS_PUBLIC_ORIGIN": "https://autovalta-fixture.example"}
        with patch.dict(os.environ, env), patch.object(website, "_database_ready"):
            with patch.object(settings, "read", return_value=configured()):
                ready = website.readiness()
                self.assertTrue(ready["ready"])
                self.assertFalse(ready["public_enabled"])
                self.assertEqual({x["key"] for x in ready["content_checks"]}, settings.CUSTOMER_TEXT_FIELDS)
                self.assertFalse(any(x["ready"] for x in ready["content_checks"]))
            with patch.object(settings, "read", return_value=configured(territory=" ")):
                ready = website.readiness()
                self.assertFalse(ready["ready"])
                self.assertFalse(next(x for x in ready["checks"] if x["key"] == "territory")["ready"])

    def test_backup_status_is_separate_from_public_launch_requirements(self):
        env = {"AUTO_PARTS_WEBSITE_PUBLIC": "0", "AUTO_PARTS_SESSION_SECRET": "fixture-" * 8,
               "AUTO_PARTS_PUBLIC_ORIGIN": "https://autovalta-fixture.example"}
        summary = {"configured": True, "healthy": False, "state": "stale",
                   "last_success_at": "2026-01-01T10:00:00+00:00"}
        with patch.dict(os.environ, env), patch.object(website, "_database_ready"), \
             patch.object(settings, "read", return_value=configured()), \
             patch("auto_parts_recovery.status", return_value=summary) as status:
            result = website.readiness()
            status.assert_called_once_with()
            self.assertTrue(result["ready"])
            self.assertFalse(result["public_enabled"])
            self.assertEqual(result["backups"], summary)
            status.side_effect = OSError("private fixture location")
            result = website.readiness()
            self.assertTrue(result["ready"])
            self.assertEqual(result["backups"]["state"], "unavailable")
            self.assertNotIn("private fixture", str(result))


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated test database not configured")
class CustomerInformationPostgres(unittest.TestCase):
    def test_new_fields_persist_and_legacy_updates_preserve_them(self):
        from psycopg import sql
        url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(url)
        self.assertIn(parsed.hostname, ("localhost", "127.0.0.1"))
        self.assertEqual(parsed.path, "/auto_parts_test")
        schema = "customer_info_fixture_" + uuid.uuid4().hex
        with patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": url}):
            with store.connection() as conn:
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                scoped = url + ("&" if "?" in url else "?") + "options=-csearch_path%3D" + schema
                with patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": scoped}):
                    data = {field: "Testinis tekstas.\nAntra eilutė." for field in settings.CUSTOMER_TEXT_FIELDS}
                    saved = settings.save(configured(**data))
                    self.assertEqual(saved, settings.read())
                    updated = settings.save(configured(revision=saved["revision"], phone="+37061234568"))
                    for field, text in data.items():
                        self.assertEqual(updated[field], text)
                    with self.assertRaises(store.InventoryConflict):
                        settings.save(configured(revision=saved["revision"], pickup_details="Stale overwrite"))
                    self.assertEqual(settings.read()["pickup_details"], data["pickup_details"])
            finally:
                with store.connection() as conn:
                    conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


if __name__ == "__main__":
    unittest.main()
