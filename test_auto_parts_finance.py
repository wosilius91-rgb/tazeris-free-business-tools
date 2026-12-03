import unittest
from datetime import datetime,timezone
from auto_parts_finance import report
class FinanceTests(unittest.TestCase):
    def test_cashflow_and_margin(self):
        now=datetime(2026,12,3,12,tzinfo=timezone.utc)
        items=[dict(id="a",name="A",kind="part",status="sold",purchase_cost_cents=4000,purchased_on="2026-10-01",actual_price_cents=7321,sold_at="2026-12-03T10:00:00+00:00"),
               dict(id="b",name="B",kind="car",status="available",purchase_cost_cents=10000,purchased_on="2026-12-02"),
               dict(id="c",name="C",status="sold",actual_price_cents=1000,sold_at="2026-12-03T10:00:00+00:00")]
        manual=[dict(id="m",category="item_cost",activity="parts",item_id="a",amount_cents=600,date="2026-12-02")]
        r=report(items,manual,"7d",now)
        self.assertEqual((r["income_cents"],r["expenses_cents"],r["cashflow_cents"]),(8321,10600,-2279))
        self.assertEqual(r["sold_known_margin_cents"],2721)
        self.assertEqual(r["missing_sold_cost_count"],1)
        self.assertEqual(r["stock_recorded_cost_cents"],10000)
        self.assertEqual(report(items,manual,"7d",now,"cars")["income_cents"],0)
        self.assertEqual(report(items,manual,"7d",now,"parts")["expenses_cents"],600)
