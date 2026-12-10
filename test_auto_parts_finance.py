import unittest
from datetime import datetime,timezone
from auto_parts_finance import report, item_financial_summary
class FinanceTests(unittest.TestCase):
    def test_car_summary_uses_only_actual_linked_facts(self):
        now=datetime(2026,12,10,12,tzinfo=timezone.utc)
        car=dict(id="a",revision=2,status="sold",purchase_cost_cents=40000,
                 purchased_on="2026-12-01",actual_price_cents=65000,sold_at="2026-12-09T12:00:00Z",quick=900)
        manual=[dict(category="item_cost",item_id="a",amount_cents=5000,date="2026-12-02"),
                dict(category="item_cost",item_id="b",amount_cents=2000,date="2026-12-02"),
                dict(category="item_cost",item_id="a",amount_cents=8000,date="2026-12-11")]
        result=item_financial_summary(car,manual,now)
        self.assertEqual((result["purchase_cost_cents"],result["additional_cost_cents"],result["total_cost_cents"],result["actual_sale_cents"],result["margin_cents"]),(40000,5000,45000,65000,20000))
        self.assertIsNone(item_financial_summary(dict(car,status="available"),manual,now)["margin_cents"])
        self.assertIsNone(item_financial_summary(dict(car,purchased_on=None),manual,now)["margin_cents"])
        self.assertIsNone(item_financial_summary(dict(car,actual_price_cents=None),manual,now)["margin_cents"])
        self.assertEqual(item_financial_summary(dict(car,actual_price_cents=0),manual,now)["margin_cents"],-45000)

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

    def test_incomplete_legacy_sales_are_not_zero_or_hidden(self):
        now=datetime(2026,12,3,12,tzinfo=timezone.utc)
        common=dict(name="Fixture",kind="part",status="sold",sold_at="2026-12-03T10:00:00+00:00",purchase_cost_cents=500,purchased_on="2026-10-01")
        items=[dict(common,id="missing"),dict(common,id="zero",actual_price_cents=0),
               dict(common,id="old",sold_at="2026-10-03T10:00:00+00:00"),
               dict(common,id="undated",sold_at=None,actual_price_cents=1000),
               dict(common,id="car",kind="car",actual_price_cents=None)]
        result=report(items,[],"7d",now,"parts")
        self.assertEqual(result["sold_count"],2)
        self.assertEqual(result["missing_sale_amount_count"],1)
        self.assertEqual(result["undated_sales_count"],1)
        self.assertEqual(result["income_cents"],0)
        self.assertEqual(result["sold_known_margin_cents"],-500)
        self.assertEqual([x["id"] for x in result["entries"]],["sale:zero"])
        self.assertEqual(report(items,[],"7d",now,"cars")["missing_sale_amount_count"],1)

    def test_invalid_sale_dates_do_not_break_ledger_or_count_future_income(self):
        now=datetime(2026,12,3,12,tzinfo=timezone.utc)
        common=dict(name="Fixture",kind="part",status="sold",actual_price_cents=1000,purchase_cost_cents=500,purchased_on="2026-10-01")
        invalid=[dict(common,id=str(i),sold_at=value) for i,value in
                 enumerate((None,"invalid","2026-12-03T11:00:00",123,{},"2026-12-03T12:01:00Z"))]
        valid=dict(common,id="valid",sold_at="2026-12-03T11:00:00Z")
        result=report(invalid+[valid],[],"7d",now,"parts")
        self.assertEqual(result["sold_count"],1)
        self.assertEqual(result["undated_sales_count"],len(invalid))
        self.assertEqual(result["income_cents"],1000)
        self.assertEqual(result["sold_known_margin_cents"],500)
        self.assertEqual([x["id"] for x in result["entries"]],["sale:valid"])

    def test_invalid_acquisition_facts_do_not_invent_expenses_or_margin(self):
        now=datetime(2026,12,3,12,tzinfo=timezone.utc)
        common=dict(name="Fixture",kind="part",status="sold",actual_price_cents=1000,sold_at="2026-12-03T10:00:00Z")
        invalid=[dict(common,id=str(i),purchase_cost_cents=cost,purchased_on=day) for i,(cost,day) in enumerate((
            (500,None),(500,123),(500,{}),(500,"invalid"),(500,"20261202"),(500,"2026-12-04"),
            (True,"2026-12-02"),(-100,"2026-12-02"),("500","2026-12-02"),(None,"2026-12-02")))]
        invalid.append(dict(common,id="after_sale",sold_at="2026-12-01T10:00:00Z",purchase_cost_cents=500,purchased_on="2026-12-02"))
        valid=dict(common,id="valid",purchase_cost_cents=500,purchased_on="2026-12-02")
        free=dict(common,id="free",purchase_cost_cents=0,purchased_on="2026-12-02")
        result=report(invalid+[valid,free],[],"7d",now,"parts")
        self.assertEqual(result["sold_count"],len(invalid)+2)
        self.assertEqual(result["missing_sold_cost_count"],len(invalid))
        self.assertEqual(result["expenses_cents"],500)
        self.assertEqual(result["sold_known_margin_cents"],1500)
        self.assertEqual(result["income_cents"],1000*(len(invalid)+2))
        stock=[dict(x,status="available") for x in invalid[:-1]]+[dict(valid,status="available")]
        stock_result=report(stock,[],"7d",now,"parts")
        self.assertEqual(stock_result["missing_stock_cost_count"],len(invalid)-1)
        self.assertEqual(stock_result["stock_recorded_cost_cents"],500)
