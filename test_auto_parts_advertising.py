import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import auto_parts_advertising as ads
import auto_parts_api as api
import auto_parts_settings as settings


def configuration(**changes):
    from copy import deepcopy
    return dict(deepcopy(settings.DEFAULTS), **changes)


class AdvertisingPlanTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,6,23,59,tzinfo=timezone.utc)

    def test_seven_distinct_private_drafts_rotate_after_24_hours(self):
        first=ads.plan(configuration(),self.now)
        second=ads.plan(configuration(),self.now+timedelta(minutes=1))
        self.assertEqual(first["mode"],"private_draft")
        self.assertFalse(first["publication_enabled"])
        self.assertFalse(first["paid_advertising"])
        drafts=first["services"]["buy"]["drafts"]
        self.assertEqual(len(drafts),7)
        self.assertEqual(len({d["headline"] for d in drafts}),7)
        self.assertEqual(len({d["text"] for d in drafts}),7)
        self.assertEqual(drafts[1:],second["services"]["buy"]["drafts"][:-1])
        self.assertEqual(ads.plan(configuration(),self.now-timedelta(hours=5)),first)
        self.assertFalse(first["services"]["transport"]["enabled"])

    def test_no_fake_contact_budget_or_private_business_fields(self):
        result=ads.plan(configuration(purchase_budget_cents=987654321,operator_name="PRIVATE-OWNER",email="private@example.lt"),self.now)
        payload=str(result)
        for hidden in ("987654321","PRIVATE-OWNER","private@example.lt","+37060000000","1000 EUR"):
            self.assertNotIn(hidden,payload)
        self.assertTrue(all("Kontaktas:" not in d["text"] for d in result["services"]["buy"]["drafts"]))

    def test_transport_requires_all_gates_and_private_owner_opt_in(self):
        current=configuration(phone="+37061234567",territory="Klaipėda",transport_details="Paruoštas tralas",
                              services={"buy":True,"transport":True,"parts":True},
                              advertising_plan={"buy":True,"transport":True})
        cases=(dict(phone=""),dict(phone="+37060000000"),dict(territory=""),dict(transport_details=""),
               dict(services={"buy":True,"transport":False,"parts":True}),dict(advertising_plan={"buy":True,"transport":False}))
        for change in cases:
            with self.subTest(change=change):
                blocked=ads.plan(dict(current,**change),self.now)["services"]["transport"]
                self.assertFalse(blocked["enabled"])
                self.assertEqual(blocked["drafts"],[])
        result=ads.plan(current,self.now)
        self.assertTrue(result["services"]["transport"]["enabled"])
        self.assertFalse(result["publication_enabled"])
        self.assertTrue(all("+37061234567" in d["text"] and "Klaipėda" in d["text"]
                            for d in result["services"]["transport"]["drafts"]))
        self.assertNotIn("Paruoštas tralas",str(result))

    def test_buy_plan_respects_service_and_planning_switch(self):
        for change in (dict(services={"buy":False,"transport":False,"parts":True}),
                       dict(advertising_plan={"buy":False,"transport":False})):
            self.assertEqual(ads.plan(configuration(**change),self.now)["services"]["buy"]["drafts"],[])

    def test_admin_only_read_route(self):
        h=SimpleNamespace(path="/api/advertising/plan",command="GET")
        with patch.object(api,"admin",return_value=False),patch.object(api,"reply") as reply,patch.object(settings,"read") as read:
            self.assertTrue(api.handle(h))
            self.assertEqual(reply.call_args.args[1],401)
            read.assert_not_called()
        with patch.object(api,"admin",return_value=True),patch.object(api,"reply") as reply,patch.object(settings,"read",return_value=configuration()):
            self.assertTrue(api.handle(h))
            self.assertEqual(reply.call_args.args[1],200)
            self.assertFalse(reply.call_args.args[2]["publication_enabled"])

    def test_plan_setting_backward_compatible_and_strict_boolean(self):
        payload=dict(name="AUTOVALTA",phone="",territory="",purchase_budget="1000",services={"buy":True,"transport":False,"parts":True},revision=0)
        self.assertNotIn("advertising_plan",settings.validate(payload))
        self.assertEqual(settings.validate(dict(payload,advertising_plan={"buy":False,"transport":True}))["advertising_plan"],{"buy":False,"transport":True})
        for wrong in ({"buy":1,"transport":False},{"buy":True},{"buy":True,"transport":False,"publish":True},None):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ValueError):
                    settings.validate(dict(payload,advertising_plan=wrong))
