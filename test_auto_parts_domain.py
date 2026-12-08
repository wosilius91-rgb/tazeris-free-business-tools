"""Regression tests for TAZERIS Auto Parts inventory rules (stdlib only).
Run: python -m unittest test_auto_parts_domain.py
"""
import unittest
from datetime import datetime, timezone, timedelta
from auto_parts_domain import money, month_ago, public_visible, sales_report, validate_valuation

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)

class InventoryRulesTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual(money("12.50"), 1250)
        for value in ("-1", "NaN", "Infinity", "1000001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                money(value)

    def test_public_visibility(self):
        self.assertTrue(public_visible({"status": "available"}, NOW))
        recent = (NOW - timedelta(days=5)).isoformat()
        old = (NOW - timedelta(days=50)).isoformat()
        self.assertTrue(public_visible({"status": "sold", "sold_at": recent}, NOW))
        self.assertFalse(public_visible({"status": "sold", "sold_at": old}, NOW))
        self.assertFalse(public_visible({"status": "draft"}, NOW))

    def test_public_sold_visibility_exactly_thirty_days_across_month_lengths(self):
        for now in (datetime(2026, 3, 31, 12, tzinfo=timezone.utc),
                    datetime(2026, 8, 31, 12, tzinfo=timezone.utc),
                    datetime(2026, 4, 30, 12, tzinfo=timezone.utc)):
            with self.subTest(now=now):
                cutoff = now - timedelta(days=30)
                for sold, expected in ((cutoff - timedelta(microseconds=1), False),
                                       (cutoff, True),
                                       (cutoff + timedelta(microseconds=1), True),
                                       (now + timedelta(seconds=1), False)):
                    self.assertEqual(public_visible({"status": "sold", "sold_at": sold.isoformat()}, now), expected)

    def test_month_end(self):
        self.assertEqual(month_ago(datetime(2026, 3, 31, tzinfo=timezone.utc), 1).day, 28)

    def test_report_periods(self):
        rows = [
            {"status": "sold", "sold_at": (NOW-timedelta(days=2)).isoformat(), "actual_price_cents": 1000},
            {"status": "sold", "sold_at": (NOW-timedelta(days=20)).isoformat(), "actual_price_cents": 2000},
            {"status": "available", "actual_price_cents": 9999},
        ]
        self.assertEqual(sales_report(rows, "7d", NOW)["revenue_cents"], 1000)
        self.assertEqual(sales_report(rows, "1m", NOW)["revenue_cents"], 3000)
        for period in ("3m", "6m", "12m"):
            self.assertEqual(sales_report(rows, period, NOW)["count"], 2)

    def test_valuation_evidence(self):
        sources = [{"url": "https://example.lt/a", "price": 80, "admin_confirmed": True}, {"url": "https://example2.lt/b", "price": 120, "admin_confirmed": True}]
        self.assertEqual(validate_valuation(100, 80, sources), (10000, 8000))
        with self.assertRaises(ValueError):
            validate_valuation(100, 110, sources)
        with self.assertRaises(ValueError):
            validate_valuation(100, 80, sources[:1])

    def test_valuation_rejects_mismatched_prices(self):
        sources = [{"url": "https://example.lt/a", "price": 80, "admin_confirmed": True}, {"url": "https://example2.lt/b", "price": 120, "admin_confirmed": True}]
        with self.assertRaises(ValueError):
            validate_valuation(200, 170, sources)
        with self.assertRaises(ValueError):
            validate_valuation(100, 90, sources)
        sources[1]["admin_confirmed"] = False
        with self.assertRaises(ValueError):
            validate_valuation(100, 80, sources)
        sources[1]["admin_confirmed"] = True
        sources[1]["url"] = "https://www.example.lt/a/?utm_source=x#photo"
        with self.assertRaises(ValueError):
            validate_valuation(100, 80, sources)

    def test_valuation_cent_rounding(self):
        sources = [{"url": "https://example.lt/a", "price": 1.01, "admin_confirmed": True}, {"url": "https://example2.lt/b", "price": 1.02, "admin_confirmed": True}]
        self.assertEqual(validate_valuation(1.02, .82, sources), (102, 82))

if __name__ == "__main__":
    unittest.main()


class IncompleteSalesReport(unittest.TestCase):
    def test_missing_amount_is_not_zero_and_does_not_break_report(self):
        from datetime import datetime, timezone
        now = datetime(2026,12,3,12,tzinfo=timezone.utc)
        sold = {"status":"sold","sold_at":"2026-12-03T10:00:00+00:00"}
        rows = [dict(sold), dict(sold,actual_price_cents=None), dict(sold,actual_price_cents=0),
                dict(sold,actual_price_cents=900), dict(sold,sold_at=None)]
        result = sales_report(rows,"7d",now)
        self.assertEqual(result["count"],4)
        self.assertEqual(result["revenue_cents"],900)
        self.assertEqual(result["missing_sale_amount_count"],2)
        self.assertEqual(result["undated_sales_count"],1)

    def test_invalid_or_future_sale_dates_are_private_and_not_reported_as_income(self):
        now = datetime(2026,12,3,12,tzinfo=timezone.utc)
        common = {"status":"sold","actual_price_cents":900}
        invalid = [dict(common,sold_at=value) for value in
                   (None, "invalid", "2026-12-03T11:00:00", 123, {}, "2026-12-03T12:01:00Z")]
        for item in invalid:
            self.assertFalse(public_visible(item,now))
        valid = dict(common,sold_at="2026-12-03T11:00:00Z")
        result = sales_report(invalid+[valid],"7d",now)
        self.assertEqual(result["count"],1)
        self.assertEqual(result["revenue_cents"],900)
        self.assertEqual(result["undated_sales_count"],len(invalid))
