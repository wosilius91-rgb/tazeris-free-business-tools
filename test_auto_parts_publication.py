"""Safety regression tests for external listing publication. Run with unittest."""
import unittest
from unittest.mock import Mock
from auto_parts_publication import (
    PLATFORMS, LISTING_PLATFORMS, ENABLED_CONNECTORS, validate_job, record_blocked, record_sale_closures, listing_status, record_price_update_intents
)

class PublicationSafetyTests(unittest.TestCase):
    def test_no_unverified_connector_is_active(self):
        self.assertEqual(ENABLED_CONNECTORS, frozenset())
        for platform in LISTING_PLATFORMS:
            with self.subTest(platform=platform), self.assertRaises(RuntimeError):
                validate_job(platform, "publish", 1000)

    def test_invalid_price_never_publishes(self):
        for price in (-1, 1.5, "100", None, True):
            with self.subTest(price=price), self.assertRaises(ValueError):
                validate_job("skelbiu_lt", "publish", price)

    def test_zero_price_cannot_be_published_or_updated(self):
        for platform in LISTING_PLATFORMS:
            for action in ("publish", "update"):
                with self.subTest(platform=platform, action=action), self.assertRaises(ValueError):
                    validate_job(platform, action, 0)

    def test_invalid_platform_or_action(self):
        for platform, action in (("unknown", "publish"), ("skelbiu_lt", "delete")):
            with self.assertRaises(ValueError):
                validate_job(platform, action, 100)

    def test_blocked_job_uses_parameterized_sql(self):
        conn = Mock()
        record_blocked(conn, "item-id", "skelbiu_lt", "publish", 2500)
        sql, params = conn.execute.call_args.args
        self.assertIn("ON CONFLICT", sql)
        self.assertEqual(params, ("item-id", "skelbiu_lt", "publish", 2500))
        self.assertNotIn("item-id", sql)

    def test_status_is_read_only_and_does_not_claim_blocked_jobs_succeeded(self):
        from datetime import datetime, timezone
        conn = Mock()
        now = datetime(2026, 11, 20, tzinfo=timezone.utc)
        conn.execute.return_value.fetchall.side_effect = [
            [("skelbiu_lt", "ext-1", "https://example.invalid/1", "active", 2500, None, now)],
            [("skelbiu_lt", "close", 2500, "blocked", 0,
              "No authorized verified connector", now)],
        ]
        state = listing_status(conn, "item-id")
        self.assertEqual(state["listings"][0]["status"], "active")
        self.assertEqual(state["jobs"][0]["status"], "blocked")
        self.assertEqual(state["connectors"]["facebook_marketplace"], "not_connected")
        self.assertEqual(conn.execute.call_count, 5)

    def test_sale_only_queues_existing_unclosed_listings(self):
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = []
        self.assertEqual(record_sale_closures(conn, "item-id"), 0)
        self.assertEqual(conn.execute.call_count, 4)  # two CREATE TABLEs + migration + SELECT

    def test_price_update_only_for_active_external_listings(self):
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = []
        self.assertEqual(record_price_update_intents(conn, "item-id", 3499), 0)
        sql, params = conn.execute.call_args.args
        self.assertIn("external_id IS NOT NULL", sql)
        self.assertIn("last_price_cents IS DISTINCT FROM %s", sql)
        self.assertEqual(params, ("item-id", 3499))
        # Two CREATE TABLEs, supersede obsolete updates, then select active listings.
        self.assertEqual(conn.execute.call_count, 5)
        supersede_sql, supersede_params = conn.execute.call_args_list[-2].args
        self.assertIn("UPDATE auto_parts_listing_jobs", supersede_sql)
        self.assertIn("status=\'superseded\'", supersede_sql)
        self.assertIn("j.action=\'update\' AND j.status=\'blocked\'", supersede_sql)
        self.assertIn("j.price_cents<>%s OR NOT EXISTS", supersede_sql)
        self.assertIn("l.last_price_cents IS DISTINCT FROM j.price_cents", supersede_sql)
        self.assertEqual(supersede_params, ("item-id", 3499))

    def test_price_update_rejects_invalid_quick_sale_price(self):
        for price in (0, -100, True, 1.5, "2000", None):
            with self.subTest(price=price), self.assertRaises(ValueError):
                record_price_update_intents(Mock(), "item-id", price)

    def test_sale_closure_only_targets_existing_open_external_ids(self):
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = []
        record_sale_closures(conn, "item-id")
        sql, params = conn.execute.call_args.args
        self.assertIn("external_id IS NOT NULL", sql)
        self.assertIn("status NOT IN ('closed','confirmed_closed')", sql)
        self.assertEqual(params, ("item-id",))

if __name__ == "__main__":
    unittest.main()
