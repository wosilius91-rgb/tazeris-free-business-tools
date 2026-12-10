"""End-to-end HTTP and PostgreSQL test using ONLY an isolated local test database.
All listing prices and photographs below are synthetic test fixtures, never live listings.
"""
import base64
import hashlib
import http.client
import json
import os
import threading
import unittest
import uuid
from io import BytesIO
from urllib.parse import urlparse
from zipfile import ZipFile
from unittest.mock import patch

from PIL import Image

@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated test database not configured")
class EndToEnd(unittest.TestCase):
    def test_linked_listing_price_reversal_and_sale(self):
        # Synthetic remote ID only: no connector and no live listing involved.
        import auto_parts_storage as store
        import auto_parts_publication as pub
        url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(url)
        self.assertIn(parsed.hostname, ("127.0.0.1", "localhost"))
        self.assertEqual(parsed.path, "/auto_parts_test")
        with patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": url}):
            store.initialize()
            with store.connection() as conn:
                pub.initialize(conn)
                key = str(uuid.uuid4())
                conn.execute("INSERT INTO auto_parts_inventory (id,payload) VALUES (%s,'{}'::jsonb)", (key,))
                for platform in pub.PLATFORMS:
                    pub.record_blocked(conn,key,platform,"publish",8500)
                conn.execute("""INSERT INTO auto_parts_external_listings
                    (inventory_id,platform,external_id,status,last_price_cents)
                    VALUES (%s,'skelbiu_lt','synthetic-test-id','active',7000)""",(key,))
                def sync(price):
                    pub.refresh_unpublished_intents(conn,key,price)
                    pub.record_price_update_intents(conn,key,price)
                    return {(j["platform"],j["action"],j["price_cents"]):j["status"]
                            for j in pub.listing_status(conn,key)["jobs"]}
                jobs=sync(8500)
                self.assertEqual(jobs["skelbiu_lt","publish",8500],"superseded")
                self.assertEqual(jobs["skelbiu_lt","update",8500],"blocked")
                jobs=sync(7500)
                self.assertEqual(jobs["skelbiu_lt","update",8500],"superseded")
                self.assertEqual(jobs["skelbiu_lt","update",7500],"blocked")
                jobs=sync(8500)
                self.assertEqual(jobs["skelbiu_lt","update",8500],"blocked")
                self.assertEqual(jobs["skelbiu_lt","update",7500],"superseded")
                jobs=sync(7000)
                self.assertFalse(any(k[:2]==("skelbiu_lt","update") and v=="blocked"
                                     for k,v in jobs.items()))
                pub.cancel_unsent_intents(conn,key)
                pub.record_sale_closures(conn,key)
                pub.record_sale_closures(conn,key)
                state=pub.listing_status(conn,key)
                self.assertEqual(len([j for j in state["jobs"] if j["action"]=="close"]),1)
                self.assertEqual(state["listings"][0]["status"],"active")
                self.assertTrue(all(j["status"]=="cancelled" for j in state["jobs"]
                                    if j["action"] in ("publish","update")))
                conn.rollback()

    def test_inventory_cycle(self):
        from auto_parts_server import Handler, ThreadingHTTPServer
        import auto_parts_storage as store
        import auto_parts_valuation_queue as queue
        url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(url)
        self.assertIn(parsed.hostname, ("127.0.0.1", "localhost"))
        self.assertEqual(parsed.path, "/auto_parts_test")
        password = "isolated-fixture-password"
        salt = b"fixture-salt-1234"
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
        env = {"AUTO_PARTS_DATABASE_URL": url, "AUTO_PARTS_SESSION_SECRET": "x"*48,
               "AUTO_PARTS_PASSWORD_HASH": f"{salt.hex()}:600000:{digest.hex()}"}
        with patch.dict(os.environ, env):
            store.initialize()
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            cookie = ""
            def call(path, data=None, authenticated=False, origin=True):
                headers = {}
                if authenticated: headers["Cookie"] = cookie
                if data is not None:
                    headers["Content-Type"] = "application/json"
                    if origin: headers["Origin"] = "https://tazeris-auto-parts.onrender.com"
                client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
                try:
                    client.request("GET" if data is None else "POST", path,
                                   None if data is None else json.dumps(data), headers)
                    response = client.getresponse()
                    return response.status, response.read(), response.getheader("Set-Cookie")
                finally:
                    client.close()
            def get(path, status, authenticated=False):
                actual, raw, _ = call(path, authenticated=authenticated)
                self.assertEqual(actual, status, (path, raw[:200]))
                return json.loads(raw)
            def post(path, data, status, authenticated=True, origin=True):
                actual, raw, header = call(path, data, authenticated, origin)
                self.assertEqual(actual, status, (path, raw[:200]))
                return json.loads(raw), header
            try:
                self.assertFalse(get("/api/session", 200)["admin"])
                get("/api/report", 401)
                get("/api/settings",401)
                post("/api/settings",{},401,False)
                self.assertEqual(get("/api/items",200),{"items":[]})
                get("/api/finance",401)
                post("/api/finance",{},401,False)
                get("/api/valuation-requests", 401)
                get("/api/backup", 401)
                self.assertEqual(call("/perziura")[0],401)
                self.assertNotIn(b"+370 600 00000",call("/perziura")[1])
                for route in ("/svetaine","/svetaine/","/svetaine/supirkimas","/svetaine/transportavimas","/svetaine/dalys","/svetaine/kontaktai"):
                    status, gate, _ = call(route)
                    self.assertEqual(status,401)
                    self.assertIn(b'id="passkey"',gate)
                    self.assertNotIn(b"+370 600 00000",gate)
                    self.assertNotIn(b'id="cards"',gate)
                self.assertEqual(call("/svetaine/neegzistuoja")[0],404)
                get("/api/preview/items",401)
                get("/api/preview/config",401)
                post("/api/items", {}, 401, False)
                post("/api/login", {"password": password}, 403, False, False)
                post("/api/login", {"password": "wrong"}, 401, False)
                _, header = post("/api/login", {"password": password}, 200, False)
                cookie = header.split(";",1)[0]
                self.assertTrue(get("/api/session",200,True)["admin"])
                settings=get("/api/settings",200,True)
                self.assertEqual(settings["name"],"AUTOVALTA")
                self.assertEqual(settings["purchase_budget_cents"],100000)
                config={"name":"AUTOVALTA","phone":"+37060000000","territory":"Tik izoliuotas testas",
                        "purchase_budget":"1200.50","services":{"buy":True,"transport":True,"parts":True},"revision":0}
                post("/api/settings",dict(config,public_launch=True),400)
                post("/api/settings",dict(config,phone="123"),400)
                post("/api/settings",config,403,True,False)
                saved=post("/api/settings",config,200)[0]
                self.assertFalse(saved["public_launch"])
                self.assertFalse(saved["external_advertising"])
                self.assertEqual(saved["purchase_budget_cents"],120050)
                self.assertEqual(get("/api/settings",200,True),saved)
                config_view=get("/api/preview/config",200,True)
                self.assertEqual(config_view["phone"],config["phone"])
                self.assertEqual(set(config_view),{"phone","territory","transport_details","services"})
                self.assertEqual(config_view["transport_details"],"")
                get("/api/preview/config",401)
                post("/api/settings",config,409)
                post("/api/settings",dict(config,revision=1,phone="",purchase_budget=1000,transport_details="Testinis tralas"),200)
                self.assertEqual(get("/api/preview/config",200,True)["transport_details"],"Testinis tralas")
                post("/api/settings",dict(config,revision=2,phone="",purchase_budget=1000),200)
                self.assertEqual(get("/api/preview/config",200,True)["transport_details"],"Testinis tralas")
                get("/api/settings",401)
                preview_status,preview_body,_=call("/perziura",authenticated=True)
                self.assertEqual(preview_status,200)
                self.assertNotIn(b"+370 600 00000",preview_body)
                self.assertIn(b"/autovalta-logo.webp?w=",preview_body)
                self.assertIn(b"/api/website/items",preview_body)
                self.assertNotIn(b"auto-parts-workshop.webp",preview_body)
                for route in ("/svetaine","/svetaine/supirkimas","/svetaine/transportavimas","/svetaine/dalys","/svetaine/kontaktai"):
                    status, page, _ = call(route,authenticated=True)
                    self.assertEqual(status,200)
                    self.assertEqual(page,preview_body)
                    self.assertIn(b'data-page="home"',page)
                    self.assertIn(b'data-page="contact"',page)
                    self.assertNotIn(b'id="sharedAdmin"',page)
                get("/api/preview/items",200,True)
                image = BytesIO()
                Image.new("RGB",(24,24),"blue").save(image,"PNG")
                raw = image.getvalue()
                photo = post("/api/upload", {"data":base64.b64encode(raw).decode(),"mime":"image/png"},201)[0]["photo"]
                self.assertEqual(call(photo)[0],404)
                self.assertEqual(call(photo,authenticated=True)[:2],(200,raw))
                # Synthetic QR is decoded locally and remains a private suggestion.
                from test_auto_parts_labels import fixture
                coded=post("/api/upload",{"data":fixture("OEM-1234567"),"mime":"image/jpeg"},201)[0]["photo"]
                label_key=str(uuid.uuid4())
                label_job={"request_id":label_key,"photo":coded,"photos":[coded]}
                label=post("/api/valuation-requests",label_job,202)[0]
                self.assertEqual(label["labels"],{"state":"found","codes":["OEM-1234567"]})
                self.assertNotIn("identity",label)
                self.assertNotIn("search",label)
                self.assertEqual(post("/api/valuation-requests",label_job,202)[0]["labels"],label["labels"])
                saved=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==label_key)
                self.assertEqual(saved["labels"],label["labels"])
                self.assertFalse(any(i["id"]==label_key for i in get("/api/items",200,True)["items"]))
                self.assertEqual(call(coded)[0],404)
                post("/api/valuation-requests/"+label_key+"/reject",{},200)
                key=str(uuid.uuid4())
                job={"request_id":key,"photo":photo,"photos":[photo]}
                self.assertEqual(post("/api/valuation-requests",job,202)[0]["status"],"pending")
                self.assertEqual(post("/api/valuation-requests",job,202)[0]["status"],"pending")
                self.assertFalse(any(i["id"]==key for i in get("/api/items",200)["items"]))
                result={"id":key,"status":"completed","name":"TESTINĖ detalė","description":"Tik izoliuoto testo duomenys",
                    "sources":[{"url":"https://example.lt/test/1","price":80,"verified_by":"chatgpt_original_listing"},
                               {"url":"https://example.lt/test/2","price":120,"verified_by":"chatgpt_original_listing"}]}
                self.assertTrue(queue.apply_one(result))
                self.assertFalse(queue.apply_one(result))
                self.assertFalse(any(i["id"]==key for i in get("/api/items",200)["items"]))
                self.assertFalse(any(i["id"]==key for i in get("/api/items",200,True)["items"]))
                self.assertEqual(call(photo)[0],404)
                get("/api/items/"+key+"/publications",404,True)
                draft=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==key)
                self.assertEqual(draft["status"],"ready")
                self.assertFalse(any(i["id"]==key for i in get("/api/preview/items",200,True)["items"]))
                self.assertEqual((draft["draft"]["market"],draft["draft"]["quick"]),(100,80))
                self.assertEqual(post("/api/valuation-requests",job,202)[0]["status"],"ready")
                approval=dict(draft["draft"],request_id=key,photo=photo,photos=[photo])
                approval["sources"]=[dict(x,admin_confirmed=True) for x in approval["sources"]]
                post("/api/items",approval,401,False)
                # Omitting or inventing a draft ID must not evade the pending
                # recognition and explicit review fences on the old endpoint.
                detached={k:v for k,v in approval.items() if k not in ("request_id","search_id","edit_revision")}
                post("/api/items",detached,400)
                post("/api/items",dict(detached,request_id="00000000-0000-4000-8000-000000000099"),409)
                self.assertFalse(any(i["photo"]==approval["photo"] for i in get("/api/items",200,True)["items"]))
                # A reserve result is a new revision, even for an older browser.
                post("/api/items",approval,409)
                approval["search_id"]=draft["draft"]["review_id"]
                approval["edit_revision"]=draft["edit_revision"]
                post("/api/items",dict(approval,edit_revision=draft["edit_revision"]-1),409)
                post("/api/items",approval,201)
                post("/api/items",approval,201)
                item=next(i for i in get("/api/items",200,True)["items"] if i["id"]==key)
                self.assertEqual((item["market"],item["quick"]),(100,80))
                demo=next(i for i in get("/api/preview/items",200,True)["items"] if i["id"]==key)
                self.assertEqual(demo["quick"],80)
                self.assertEqual(demo["photo"],photo)
                self.assertEqual(demo["kind"],"part")
                self.assertFalse(set(demo)-{"id","name","description","quick","status","photo","photos","kind"})
                self.assertEqual(get("/api/items",200),{"items":[]})
                self.assertEqual(call(photo)[0],404)
                self.assertEqual(call(photo,authenticated=True)[:2],(200,raw))
                self.assertEqual(store.get_image(photo.rsplit("/",1)[1])[1],raw)
                jobs=get("/api/items/"+key+"/publications",200,True)
                self.assertEqual(len(jobs["jobs"]),2)
                self.assertTrue(all(j["status"]=="blocked" and j["price_cents"]==8000 for j in jobs["jobs"]))
                post("/api/items/"+key+"/price",{"quick":75,"revision":item["revision"]},401,False)
                updated=post("/api/items/"+key+"/price",{"quick":75,"revision":item["revision"]},200)[0]
                jobs=get("/api/items/"+key+"/publications",200,True)["jobs"]
                self.assertEqual(len([j for j in jobs if j["status"]=="blocked" and j["price_cents"]==7500]),2)
                self.assertEqual(len([j for j in jobs if j["status"]=="superseded" and j["price_cents"]==8000]),2)
                reverted=post("/api/items/"+key+"/price",{"quick":80,"revision":updated["revision"]},200)[0]
                jobs=get("/api/items/"+key+"/publications",200,True)["jobs"]
                self.assertEqual(len([j for j in jobs if j["status"]=="blocked" and j["price_cents"]==8000]),2)
                updated=post("/api/items/"+key+"/price",{"quick":75,"revision":reverted["revision"]},200)[0]
                post("/api/items/"+key+"/sell",{"actual_price":73.21,"revision":item["revision"]},409)
                post("/api/items/"+key+"/sell",{"actual_price":73.21,"revision":updated["revision"]},200)
                self.assertEqual(get("/api/items",200),{"items":[]})
                self.assertEqual(call(photo)[0],404)
                demo=next(i for i in get("/api/preview/items",200,True)["items"] if i["id"]==key)
                self.assertEqual(demo["status"],"sold")
                self.assertEqual(demo["quick"],75)
                self.assertNotIn("actual_price_cents",demo)
                jobs=get("/api/items/"+key+"/publications",200,True)["jobs"]
                self.assertEqual(len(jobs),4)
                self.assertTrue(all(j["status"]=="cancelled" for j in jobs))
                # Actual costs and manual ledger entries are private and auditable.
                sold_item=next(i for i in get("/api/items",200,True)["items"] if i["id"]==key)
                sale_path="/api/items/"+key+"/sale-correction"
                history_path="/api/items/"+key+"/sale-history"
                original_sold_at=sold_item["sold_at"]
                correction={"revision":sold_item["revision"],"actual_price":"75.21"}
                post(sale_path,correction,401,False)
                post(sale_path,correction,403,True,False)
                get(history_path,401)
                post(sale_path,dict(correction,actual_price="-1"),400)
                post(sale_path,dict(correction,revision=True),400)
                corrected=post(sale_path,correction,200)[0]
                post(sale_path,correction,409)
                self.assertEqual(post(sale_path,dict(correction,revision=corrected["revision"]),200)[0],corrected)
                history=get(history_path,200,True)
                self.assertEqual([(x["event"],x["previous_price_cents"],x["actual_price_cents"]) for x in history["entries"]],
                                 [("correction",7321,7521),("sale",None,7321)])
                sold_item=next(i for i in get("/api/items",200,True)["items"] if i["id"]==key)
                self.assertEqual((sold_item["status"],sold_item["sold_at"],sold_item["quick"]),("sold",original_sold_at,75))
                self.assertEqual(get("/api/items/"+key+"/publications",200,True)["jobs"],jobs)
                from datetime import datetime
                from zoneinfo import ZoneInfo
                today=datetime.now(ZoneInfo("Europe/Vilnius")).date().isoformat()
                cost={"revision":sold_item["revision"],"purchase_cost":"40.00","purchased_on":today,"kind":"part"}
                post("/api/items/"+key+"/cost",cost,401,False)
                post("/api/items/"+key+"/cost",cost,200)
                post("/api/items/"+key+"/cost",cost,409)
                ledger={"id":str(uuid.uuid4()),"category":"item_cost","activity":"parts","amount":"5.10","date":today,"item_id":key,"note":"Testinis remontas"}
                post("/api/finance",ledger,200)
                post("/api/finance",ledger,200)
                post("/api/finance",dict(ledger,amount=6),409)
                post("/api/finance",dict(ledger,revision=1,amount=6),200)
                post("/api/finance",dict(ledger,revision=1,amount=7),409)
                report=get("/api/finance?period=7d&activity=parts",200,True)
                entries=[x for x in report["entries"] if x.get("item_id")==key]
                self.assertEqual(len(entries),3)
                self.assertEqual(sum(x["amount_cents"] for x in entries if x["category"]!="sale"),4600)
                self.assertEqual(sum(x["amount_cents"] for x in entries if x["category"]=="sale"),7521)
                self.assertEqual(len([x for x in entries if x["automatic"]]),2)
                self.assertGreaterEqual(report["sold_known_margin_cents"],2921)
                self.assertEqual(get("/api/items",200),{"items":[]})
                public=next(i for i in get("/api/preview/items",200,True)["items"] if i["id"]==key)
                self.assertNotIn("purchase_cost_cents",public)
                self.assertNotIn("purchased_on",public)
                self.assertNotIn("market",public)
                with store.connection() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_cashbook_audit WHERE entry_id=%s",(ledger["id"],)).fetchone()[0],2)
                    self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_cost_audit WHERE item_id=%s",(key,)).fetchone()[0],1)
                # Manual fallback cannot create an item for a different gallery.
                manual_key=str(uuid.uuid4())
                post("/api/valuation-requests",{"request_id":manual_key,"photo":photo,"photos":[photo]},202)
                second=BytesIO()
                Image.new("RGB",(24,24),"red").save(second,"PNG")
                other=post("/api/upload",{"data":base64.b64encode(second.getvalue()).decode(),"mime":"image/png"},201)[0]["photo"]
                manual={"request_id":manual_key,"photo":other,"photos":[other],
                    "name":"Izoliuoto testo detalė","description":"Tik testas","market":100,"quick":80,
                    "sources":[{"url":"https://example.lt/test/3","price":80,"admin_confirmed":True},
                               {"url":"https://example.lt/test/4","price":120,"admin_confirmed":True}]}
                post("/api/items",manual,409)
                manual.update(photo=photo,photos=[photo],kind="car",purchase_cost="42.50",purchased_on="2026-12-03")
                # A legacy client cannot approve an upload while recognition is
                # pending. Explicitly save the owner's reviewed manual quote
                # first, then use its current revision for inventory approval.
                post("/api/items",manual,409)
                pending_manual=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==manual_key)
                self.assertFalse(any(i["id"]==manual_key for i in get("/api/items",200,True)["items"]))
                manual_review=post("/api/valuation-requests/"+manual_key+"/identity",{
                    "name":manual["name"],"description":manual["description"],
                    "edit_revision":pending_manual["edit_revision"],
                    "review":{"market":manual["market"],"quick":manual["quick"],"sources":manual["sources"]}},200)[0]
                manual.update(search_id=manual_review["review_id"],edit_revision=manual_review["edit_revision"])
                post("/api/items",dict(manual,photo=other,photos=[other]),409)
                self.assertFalse(any(i["id"]==manual_key for i in get("/api/items",200,True)["items"]))
                post("/api/items",manual,201)
                post("/api/items",manual,201)
                car=next(i for i in get("/api/items",200,True)["items"] if i["id"]==manual_key)
                self.assertEqual(car["kind"],"car")
                self.assertEqual(car["purchase_cost_cents"],4250)
                post("/api/items/"+manual_key+"/sale-correction",{"revision":car["revision"],"actual_price":10},409)
                public_car=next(i for i in get("/api/preview/items",200,True)["items"] if i["id"]==manual_key)
                self.assertEqual(public_car["kind"],"car")
                self.assertNotIn("purchase_cost_cents",public_car)
                # Owner observations cannot publish and cannot impersonate channel confirmation.
                observed_path="/api/items/"+manual_key+"/publication-observation"
                listing_path="/api/items/"+manual_key+"/publications"
                observation={"action":"link","confirm":True,"revision":car["revision"],
                    "url":"https://www.facebook.com/marketplace/item/987654321012345/?tracking=test","price":"80.00"}
                post(observed_path,observation,401,False)
                post(observed_path,observation,403,True,False)
                post(observed_path,dict(observation,confirm=False),400)
                post(observed_path,dict(observation,url="https://example.invalid/987654321012345"),400)
                post(observed_path,dict(observation,revision=car["revision"]+1),409)
                first=post(observed_path,observation,200)[0]
                self.assertEqual(post(observed_path,observation,200)[0],first)
                self.assertEqual(first["connectors"]["facebook_marketplace"],"not_connected")
                self.assertEqual(len(first["listings"]),1)
                self.assertEqual(first["listings"][0]["status"],"owner_reported_active")
                self.assertEqual(first["listings"][0]["external_url"],"https://www.facebook.com/marketplace/item/987654321012345/")
                self.assertEqual(first["listings"][0]["last_price_cents"],8000)
                self.assertFalse(any(j["platform"]=="facebook_marketplace" and j["action"]=="publish" and j["status"]=="blocked" for j in first["jobs"]))
                post(observed_path,dict(observation,url="https://www.facebook.com/marketplace/item/987654321012346/"),409)
                close={"action":"report_closed","confirm":True,"revision":car["revision"],
                    "platform":"facebook_marketplace","external_id":"987654321012345"}
                post(observed_path,close,409)
                updated_car=post("/api/items/"+manual_key+"/price",{"quick":75,"revision":car["revision"]},200)[0]
                pending=get(listing_path,200,True)
                self.assertTrue(any(j["platform"]=="facebook_marketplace" and j["action"]=="update" and j["price_cents"]==7500 and j["status"]=="blocked" for j in pending["jobs"]))
                sold_car=post("/api/items/"+manual_key+"/sell",{"actual_price":75,"revision":updated_car["revision"]},200)[0]
                summary_path="/api/items/"+manual_key+"/finance-summary"
                get(summary_path,401)
                result_summary=get(summary_path,200,True)
                self.assertEqual(result_summary["purchase_cost_cents"],4250)
                self.assertEqual(result_summary["additional_cost_cents"],0)
                self.assertEqual(result_summary["actual_sale_cents"],7500)
                self.assertEqual(result_summary["margin_cents"],3250)
                self.assertEqual(result_summary["revision"],sold_car["revision"])
                get("/api/items/"+str(uuid.uuid4())+"/finance-summary",404,True)
                close["revision"]=sold_car["revision"]
                get("/api/publication-closures",401)
                closures=get("/api/publication-closures",200,True)["closures"]
                self.assertEqual([(c["platform"],c["status"]) for c in closures if c["item_id"]==manual_key],
                                 [("facebook_marketplace","owner_reported_active")])
                pending=get(listing_path,200,True)
                self.assertTrue(any(j["platform"]=="facebook_marketplace" and j["action"]=="close" and j["status"]=="blocked" for j in pending["jobs"]))
                self.assertFalse(any(j["action"] in ("publish","update") and j["status"]=="blocked" for j in pending["jobs"]))
                # A late owner correction of the observed price must not
                # generate another remote closure intent for the same listing.
                corrected=post(observed_path,dict(observation,revision=sold_car["revision"],price="79.00"),200)[0]
                self.assertEqual(corrected["listings"][0]["last_price_cents"],7900)
                self.assertEqual(len([j for j in corrected["jobs"]
                                      if j["platform"]=="facebook_marketplace" and j["action"]=="close"]),1)
                self.assertFalse(any(j["action"] in ("publish","update") and j["status"]=="blocked" for j in corrected["jobs"]))
                reported=post(observed_path,close,200)[0]
                self.assertEqual(len([j for j in reported["jobs"]
                                      if j["platform"]=="facebook_marketplace" and j["action"]=="close"]),1)
                self.assertEqual(reported["listings"][0]["status"],"owner_reported_closed")
                closures=get("/api/publication-closures",200,True)["closures"]
                self.assertEqual([(c["platform"],c["status"]) for c in closures if c["item_id"]==manual_key],
                                 [("facebook_marketplace","owner_reported_closed")])
                self.assertTrue(all(set(c)=={"item_id","name","platform","status"} for c in closures))
                self.assertTrue(any(j["action"]=="close" and j["status"]=="blocked" for j in reported["jobs"]))
                self.assertEqual(post(observed_path,close,200)[0],reported)
                # Correct a mistaken owner closure if the same listing is
                # actually still active. The original close intent is retained.
                reopened=post(observed_path,dict(observation,revision=sold_car["revision"],price="79.00"),200)[0]
                self.assertEqual(reopened["listings"][0]["status"],"owner_reported_active")
                self.assertEqual(len([j for j in reopened["jobs"] if j["platform"]=="facebook_marketplace" and j["action"]=="close"]),1)
                self.assertFalse(any(j["action"] in ("publish","update") and j["status"]=="blocked" for j in reopened["jobs"]))
                self.assertEqual(post(observed_path,dict(observation,revision=sold_car["revision"],price="79.00"),200)[0],reopened)
                self.assertEqual(post(observed_path,close,200)[0]["listings"][0]["status"],"owner_reported_closed")
                # Additional portals may only be linked as owner observations.
                # A sold car discovered on either portal must immediately appear
                # in the closure queue without any publish/update intention.
                for platform, remote_id, original in (
                    ("autoplius_lt", "123456789", "https://autoplius.lt/skelbimai/test-car-123456789.html"),
                    ("autogidas_lt", "987654321", "https://autogidas.lt/skelbimas/test-car-987654321.html"),
                ):
                    late = dict(observation, revision=sold_car["revision"], url=original)
                    linked = post(observed_path, late, 200)[0]
                    self.assertEqual(post(observed_path, late, 200)[0], linked)
                    observed = next(l for l in linked["listings"] if l["platform"] == platform)
                    self.assertEqual(observed["external_url"], original)
                    self.assertEqual(observed["status"], "owner_reported_active")
                    self.assertEqual(linked["connectors"][platform], "not_connected")
                    self.assertEqual([(j["action"], j["status"]) for j in linked["jobs"] if j["platform"] == platform],
                                     [("close", "blocked")])
                    closed = post(observed_path, dict(close, platform=platform, external_id=remote_id), 200)[0]
                    self.assertEqual(next(l for l in closed["listings"] if l["platform"] == platform)["status"],
                                     "owner_reported_closed")
                    self.assertIn((platform,"owner_reported_closed"), [(c["platform"],c["status"])
                        for c in get("/api/publication-closures",200,True)["closures"] if c["item_id"]==manual_key])
                get(listing_path,401)
                self.assertEqual(get("/api/items",200),{"items":[]})
                with store.connection() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_cost_audit WHERE item_id=%s",(manual_key,)).fetchone()[0],1)
                self.assertFalse(queue.apply_one(dict(result,id=manual_key)))
                with store.connection() as conn:
                    self.assertEqual(conn.execute("SELECT status FROM auto_parts_valuation_queue WHERE id=%s",(manual_key,)).fetchone()[0],"completed")
                for period in ("7d","1m","3m","6m","12m"):
                    report=get("/api/report?period="+period,200,True)
                    self.assertGreaterEqual(report["revenue_cents"],7321)
                # The dormant owner's radar is durable and included in a portable
                # export without connecting a provider or activating monitoring.
                radar_state=get("/api/radar/state",200,True)
                self.assertEqual(radar_state["connection"],"disconnected")
                self.assertFalse(radar_state["monitoring"])
                status, backup, _=call("/api/backup",authenticated=True)
                self.assertEqual(status,200)
                with ZipFile(BytesIO(backup)) as z:
                    self.assertIsNone(z.testzip())
                    self.assertIn("auto_parts_valuation_queue.jsonl",z.namelist())
                    self.assertIn("auto_parts_sale_audit.jsonl",z.namelist())
                    sale_rows=[json.loads(line) for line in z.read("auto_parts_sale_audit.jsonl").splitlines()]
                    self.assertEqual(len([row for row in sale_rows if row["item_id"]==key]),2)
                    manifest=json.loads(z.read("manifest.json"))
                    for table in ("auto_parts_radar_config","auto_parts_radar_groups","auto_parts_radar_items"):
                        self.assertIn(table+".jsonl",z.namelist())
                        self.assertIsInstance(manifest["tables"][table],int)
                    self.assertEqual(manifest["tables"]["auto_parts_radar_config"],1)
                    self.assertFalse(any("sessions" in n for n in z.namelist()))
                    self.assertEqual(z.read("images/"+photo.rsplit("/",1)[1]+".png"),raw)
                # Private edits survive reload; rejection and approval cannot race into a publication.
                reject_key=str(uuid.uuid4())
                red_job={"request_id":reject_key,"photo":other,"photos":[other]}
                post("/api/valuation-requests",red_job,202)
                identity_path="/api/valuation-requests/"+reject_key+"/identity"
                reject_path="/api/valuation-requests/"+reject_key+"/reject"
                identity={"name":"Patikslintas OEM","description":"Privatus aprašymas"}
                post(identity_path,identity,401,False)
                post(identity_path,identity,403,True,False)
                post(identity_path,identity,200)
                draft=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==reject_key)
                self.assertEqual(draft["identity"],identity)
                self.assertEqual(call(other)[0],404)
                self.assertFalse(any(i["id"]==reject_key for i in get("/api/items",200)["items"]))
                search_path="/api/valuation-requests/"+reject_key+"/search"
                post(search_path,identity,401,False)
                fixture={"prices":[{"url":"https://example.lt/test/9","price":80,"verified":False,"source":"search_snippet"}],"candidates":[]}
                with patch("auto_parts_server.price_results",return_value=(200,fixture)):
                    post(search_path,identity,200)
                draft=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==reject_key)
                self.assertEqual(draft["search"]["state"],"needs_review")
                self.assertEqual(draft["search"]["prices"],fixture["prices"])
                self.assertNotIn("token",draft["search"])
                self.assertEqual(call(other)[0],404)
                self.assertFalse(any(i["id"]==reject_key for i in get("/api/items",200)["items"]))
                token=queue.begin_search(reject_key,identity["name"],identity["description"])
                post(identity_path,dict(identity,name="Pakeistas OEM"),200)
                self.assertFalse(queue.finish_search(reject_key,token,200,fixture))
                self.assertFalse(queue.apply_one(dict(result,id=reject_key)))
                post(reject_path,{},401,False)
                current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==reject_key)
                self.assertGreater(current["edit_revision"],draft["edit_revision"])
                post(reject_path,dict(edit_revision=draft["edit_revision"]),409)
                post(reject_path,dict(edit_revision=True),400)
                current_after=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==reject_key)
                self.assertEqual(current_after["identity"],current["identity"])
                self.assertEqual(current_after["edit_revision"],current["edit_revision"])
                post(reject_path,dict(edit_revision=current["edit_revision"]),200)
                post(reject_path,dict(edit_revision=current["edit_revision"]),200)
                post(identity_path,identity,409)
                self.assertEqual(post("/api/valuation-requests",red_job,202)[0]["status"],"rejected")
                self.assertFalse(queue.apply_one(dict(result,id=reject_key)))
                post("/api/items",dict(manual,request_id=reject_key,photo=other,photos=[other]),409)
                get("/api/items/"+reject_key+"/publications",404,True)
                self.assertEqual(call(other)[0],404)
                post("/api/valuation-requests/"+manual_key+"/reject",{},409)
                # Reviewed quotes are durable, but never create stock or publications.
                review_key=str(uuid.uuid4())
                post("/api/valuation-requests",dict(red_job,request_id=review_key),202)
                review_path="/api/valuation-requests/"+review_key+"/identity"
                verified={"market":100,"quick":80,"sources":manual["sources"]}
                review_data=dict(identity,review=verified)
                post(review_path,review_data,401,False)
                post(review_path,dict(identity,review=dict(verified,market=999)),400)
                post(review_path,review_data,200)
                reviewed=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                self.assertEqual(reviewed["status"],"ready")
                self.assertTrue(reviewed["draft"]["reviewed_by_admin"])
                self.assertEqual(reviewed["draft"]["market"],100)
                replay=post("/api/valuation-requests",dict(red_job,request_id=review_key),202)[0]
                self.assertEqual(replay["status"],"ready")
                self.assertEqual(replay["draft"],reviewed["draft"])
                self.assertTrue(all(x["admin_confirmed"] for x in reviewed["draft"]["sources"]))
                self.assertFalse(any(i["id"]==review_key for i in get("/api/items",200,True)["items"]))
                self.assertFalse(any(i["id"]==review_key for i in get("/api/preview/items",200,True)["items"]))
                get("/api/items/"+review_key+"/publications",404,True)
                # A changed condition/description invalidates the reviewed quote
                # even if the OEM is unchanged. The old approval must not publish.
                post(review_path,dict(identity,description="Įtrūkusi detalė",edit_revision=reviewed["edit_revision"]),200)
                modified=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                self.assertEqual(modified["status"],"needs_review")
                self.assertIsNone(modified["draft"])
                post("/api/items",dict(reviewed["draft"],request_id=review_key,photo=other,photos=[other],search_id=reviewed["draft"]["review_id"],edit_revision=modified["edit_revision"]),409)
                # No current quote is not a valid revision: omitting the search
                # ID must not revive discarded evidence after changing identity.
                post("/api/items",dict(reviewed["draft"],request_id=review_key,photo=other,photos=[other],edit_revision=modified["edit_revision"]),409)
                self.assertFalse(any(i["id"]==review_key for i in get("/api/items",200,True)["items"]))
                self.assertFalse(any(i["id"]==review_key for i in get("/api/preview/items",200,True)["items"]))
                post(review_path,review_data,200)
                reviewed=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                # A fresh search for the same OEM must not restore a stale reviewed
                # quote when the phone reloads while the new search is pending.
                same_search=queue.enqueue_search(review_key,identity["name"],identity["description"])
                changed=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                self.assertEqual(changed["status"],"needs_review")
                self.assertIsNone(changed["draft"])
                self.assertEqual(changed["search"]["search_id"],same_search)
                self.assertEqual(queue.enqueue_search(review_key,identity["name"],identity["description"]),same_search)
                stale_approval=dict(reviewed["draft"],request_id=review_key,photo=other,photos=[other])
                post("/api/items",stale_approval,409)
                self.assertFalse(any(i["id"]==review_key for i in get("/api/items",200,True)["items"]))
                claim=queue.claim_async_search()
                self.assertEqual(claim[0],review_key)
                post("/api/items",stale_approval,409)
                get("/api/items/"+review_key+"/publications",404,True)
                post(review_path,review_data,200)
                self.assertFalse(queue.finish_search(review_key,claim[2],200,fixture))
                same_token=queue.begin_search(review_key,identity["name"],identity["description"])
                changed=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                self.assertEqual(changed["status"],"needs_review")
                self.assertIsNone(changed["draft"])
                post(review_path,review_data,200)
                self.assertFalse(queue.finish_search(review_key,same_token,200,fixture))
                token=queue.begin_search(review_key,"Kitas OEM","Pakeistas")
                changed=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                self.assertIsNone(changed["draft"])
                post(review_path,review_data,200)
                self.assertFalse(queue.finish_search(review_key,token,200,fixture))
                post(review_path,dict(identity,review=None),200)
                cleared=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                self.assertIsNone(cleared["draft"])
                post(review_path,review_data,200)
                reviewed=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==review_key)
                reviewed_approval=dict(reviewed["draft"],request_id=review_key,photo=other,photos=[other])
                first_revision=reviewed["draft"]["review_id"]
                first_edit_revision=reviewed["edit_revision"]
                saved=post(review_path,dict(review_data,edit_revision=first_edit_revision),200)[0]
                second_revision=saved["review_id"]
                self.assertEqual(saved["edit_revision"],first_edit_revision+1)
                post(review_path,dict(review_data,edit_revision=first_edit_revision),409)
                post("/api/valuation-requests/"+review_key+"/search",dict(identity,edit_revision=first_edit_revision,**{"async":True}),409)
                post("/api/items",dict(reviewed_approval,search_id=second_revision,edit_revision=first_edit_revision),409)
                self.assertNotEqual(first_revision,second_revision)
                post("/api/items",reviewed_approval,409)
                post("/api/items",dict(reviewed_approval,search_id=first_revision),409)
                self.assertFalse(any(i["id"]==review_key for i in get("/api/items",200,True)["items"]))
                get("/api/items/"+review_key+"/publications",404,True)
                reviewed_approval["search_id"]=second_revision
                reviewed_approval["edit_revision"]=saved["edit_revision"]
                post("/api/items",reviewed_approval,201)
                post("/api/items",reviewed_approval,201)
                # Event-driven search is durable and never approves a draft.
                async_key=str(uuid.uuid4())
                post("/api/valuation-requests",{"request_id":async_key,"photo":other,"photos":[other]},202)
                async_path="/api/valuation-requests/"+async_key+"/search"
                request=dict(identity,**{"async":True})
                post(async_path,request,401,False)
                accepted=post(async_path,request,202)[0]
                self.assertEqual(post(async_path,request,202)[0]["search_id"],accepted["search_id"])
                entry=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertEqual(entry["search"]["state"],"queued")
                self.assertNotIn("token",entry["search"])
                for invalid_token in (None,"",False,"not-a-lease"):
                    self.assertFalse(queue.finish_search(async_key,invalid_token,200,fixture))
                claim=queue.claim_async_search()
                self.assertEqual(claim[:2],(async_key,identity["name"]))
                self.assertIsNone(queue.claim_async_search())
                # Simulate a crash after a lease was claimed.
                with store.connection() as conn:
                    conn.execute("""UPDATE auto_parts_valuation_queue SET
                        search_payload=jsonb_set(search_payload,'{started_at}','0'::jsonb)
                        WHERE id=%s""",(async_key,))
                replacement=queue.claim_async_search()
                self.assertEqual(replacement[:2],claim[:2])
                self.assertNotEqual(replacement[2],claim[2])
                self.assertFalse(queue.finish_search(async_key,claim[2],200,fixture))
                self.assertTrue(queue.finish_search(async_key,replacement[2],200,fixture))
                entry=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertEqual(entry["search"]["search_id"],accepted["search_id"])
                self.assertEqual(entry["search"]["prices"],fixture["prices"])
                self.assertEqual(entry["search"]["state"],"needs_review")
                self.assertFalse(queue.finish_search(async_key,None,503,{"prices":[]}))
                self.assertFalse(queue.finish_search(async_key,replacement[2],503,{"prices":[]}))
                self.assertNotIn("token",entry["search"])
                self.assertFalse(any(i["id"]==async_key for i in get("/api/preview/items",200,True)["items"]))
                self.assertFalse(any(i["id"]==async_key for i in get("/api/items",200)["items"]))
                self.assertEqual(call(other)[0],404)
                accepted=post(async_path,request,202)[0]
                self.assertTrue(queue.process_async_search(lambda name, **_:(200,fixture)))
                entry=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertEqual(entry["search"]["state"],"needs_review")
                self.assertEqual(entry["search"]["search_id"],accepted["search_id"])
                # A temporary upstream outage must not require another tap.
                # Preserve the search ID, wait between attempts, and stop after
                # three failures. A retry never changes inventory or visibility.
                retry=post(async_path,request,202)[0]
                unavailable=lambda name, **_:(503,{"error":"Laikinai nepasiekiama","prices":[],"candidates":[]})
                for attempt in (1,2,3):
                    self.assertTrue(queue.process_async_search(unavailable))
                    current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                    self.assertEqual(current["search"]["search_id"],retry["search_id"])
                    self.assertNotIn("token",current["search"])
                    self.assertFalse(any(i["id"]==async_key for i in get("/api/preview/items",200,True)["items"]))
                    self.assertEqual(call(other)[0],404)
                    if attempt<3:
                        self.assertEqual(current["search"]["state"],"queued")
                        self.assertEqual(current["search"]["attempts"],attempt)
                        self.assertEqual(post(async_path,request,202)[0]["search_id"],retry["search_id"])
                        self.assertIsNone(queue.claim_async_search())
                        with store.connection() as conn:
                            conn.execute("""UPDATE auto_parts_valuation_queue SET
                                search_payload=jsonb_set(search_payload,'{retry_after}','0'::jsonb)
                                WHERE id=%s""",(async_key,))
                    else:
                        self.assertEqual(current["search"]["state"],"failed")
                        self.assertIsNone(queue.claim_async_search())
                # Failed responses cannot supply evidence, even when the upstream
                # accidentally attaches a previously cached successful payload.
                failed=post(async_path,request,202)[0]
                self.assertTrue(queue.process_async_search(lambda name, **_:(400,fixture)))
                current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertEqual(current["search"]["search_id"],failed["search_id"])
                self.assertEqual(current["search"]["state"],"failed")
                self.assertEqual(current["search"]["prices"],[])
                self.assertEqual(current["search"]["candidates"],[])
                self.assertEqual(current["search"]["attempts"],1)
                # Malformed successful responses consume bounded retries, rather
                # than crashing completion or leaving an unusable draft payload.
                malformed=post(async_path,request,202)[0]
                invalid=lambda name, **_:(200,{"prices":None,"candidates":[]})
                for attempt in (1,2,3):
                    self.assertTrue(queue.process_async_search(invalid))
                    current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                    self.assertEqual(current["search"]["search_id"],malformed["search_id"])
                    self.assertEqual(current["search"]["attempts"],attempt)
                    self.assertNotIn("token",current["search"])
                    if attempt<3:
                        self.assertEqual(current["search"]["state"],"queued")
                        with store.connection() as conn:
                            conn.execute("""UPDATE auto_parts_valuation_queue SET
                                search_payload=jsonb_set(search_payload,'{retry_after}','0'::jsonb)
                                WHERE id=%s""",(async_key,))
                    else:
                        self.assertEqual(current["search"]["state"],"failed")
                        self.assertEqual(current["search"]["prices"],[])
                        self.assertEqual(current["search"]["candidates"],[])
                self.assertFalse(any(i["id"]==async_key for i in get("/api/preview/items",200,True)["items"]))
                self.assertEqual(call(other)[0],404)
                # Three interrupted leases must also exhaust the retry budget.
                interrupted=post(async_path,request,202)[0]
                expired_tokens=[]
                for attempt in (1,2,3):
                    lease=queue.claim_async_search()
                    self.assertEqual(lease[:2],(async_key,identity["name"]))
                    self.assertNotIn(lease[2],expired_tokens)
                    expired_tokens.append(lease[2])
                    with store.connection() as conn:
                        conn.execute("""UPDATE auto_parts_valuation_queue SET
                            search_payload=jsonb_set(search_payload,'{started_at}','0'::jsonb)
                            WHERE id=%s""",(async_key,))
                self.assertIsNone(queue.claim_async_search())
                current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertEqual(current["search"]["state"],"failed")
                self.assertEqual(current["search"]["search_id"],interrupted["search_id"])
                self.assertEqual(current["search"]["attempts"],3)
                self.assertNotIn("token",current["search"])
                self.assertEqual(current["search"]["prices"],[])
                for expired in expired_tokens:
                    self.assertFalse(queue.finish_search(async_key,expired,200,fixture))
                self.assertFalse(any(i["id"]==async_key for i in get("/api/preview/items",200,True)["items"]))
                self.assertEqual(call(other)[0],404)
                # A later manual retry may succeed; the search is still private.
                retry=post(async_path,request,202)[0]
                self.assertTrue(queue.process_async_search(unavailable))
                with store.connection() as conn:
                    conn.execute("""UPDATE auto_parts_valuation_queue SET
                        search_payload=jsonb_set(search_payload,'{retry_after}','0'::jsonb)
                        WHERE id=%s""",(async_key,))
                self.assertTrue(queue.process_async_search(lambda name, **_:(200,fixture)))
                current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertEqual(current["search"]["state"],"needs_review")
                self.assertEqual(current["search"]["search_id"],retry["search_id"])
                # A changed condition/description must supersede even an in-flight
                # search with the same OEM, and invalidate its finished evidence.
                first=post(async_path,request,202)[0]
                lease=queue.claim_async_search()
                changed_request=dict(request,description="Įtrūkusi detalė")
                second=post(async_path,changed_request,202)[0]
                self.assertNotEqual(first["search_id"],second["search_id"])
                self.assertFalse(queue.finish_search(async_key,lease[2],200,fixture))
                with patch("auto_parts_server.price_results",return_value=(200,fixture)) as lookup:
                    self.assertTrue(queue.process_async_search(lookup))
                    lookup.assert_not_called()
                    current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                    self.assertEqual(current["search"]["prices"],[])
                    self.assertEqual(current["search"]["candidates"],[])
                    self.assertIn("galima žala",current["search"]["notice"])
                    sync=post(async_path,dict(changed_request, **{"async":False}),200)[0]
                    self.assertEqual(sync["prices"],[])
                    self.assertIn("galima žala",sync["notice"])
                    lookup.assert_not_called()
                post("/api/valuation-requests/"+async_key+"/identity",dict(identity,description="Sulūžusi detalė"),200)
                current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==async_key)
                self.assertIsNone(current.get("search"))
                self.assertFalse(any(i["id"]==async_key for i in get("/api/preview/items",200,True)["items"]))
                post(async_path,request,202)
                post("/api/valuation-requests/"+async_key+"/identity",dict(identity,name="Naujas OEM"),200)
                self.assertIsNone(queue.claim_async_search())
                self.assertFalse(queue.apply_one(dict(result,id=async_key)))
                # The upload itself queues the known-identity search, even
                # when the browser disappears before a second HTTP request.
                hinted_key=str(uuid.uuid4())
                hinted={"request_id":hinted_key,"photo":other,"photos":[other],"hint":identity["name"]}
                post("/api/valuation-requests",hinted,401,False)
                initial=post("/api/valuation-requests",hinted,202)[0]
                self.assertEqual(initial["status"],"needs_review")
                self.assertEqual(initial["identity"]["name"],identity["name"])
                self.assertEqual(initial["search"]["state"],"queued")
                self.assertNotIn("token",initial["search"])
                repeated=post("/api/valuation-requests",dict(hinted,hint="Kitas modelis"),202)[0]
                self.assertEqual(repeated["search"]["search_id"],initial["search"]["search_id"])
                self.assertEqual(repeated["identity"],initial["identity"])
                self.assertFalse(any(i["id"]==hinted_key for i in get("/api/preview/items",200,True)["items"]))
                self.assertTrue(queue.process_async_search(lambda name, **_:(200,fixture)))
                finished=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==hinted_key)
                self.assertEqual(finished["search"]["state"],"needs_review")
                self.assertEqual(finished["search"]["search_id"],initial["search"]["search_id"])
                self.assertEqual(call(other)[0],404)
                self.assertFalse(queue.apply_one(dict(result,id=hinted_key)))
                # Even a finished search must reject a stale quote from another tab.
                old_quote=dict(stale_approval,request_id=hinted_key)
                post("/api/items",old_quote,409)
                post("/api/items",dict(old_quote,search_id=same_search),409)
                post("/api/items",dict(old_quote,search_id="invalid"),400)
                self.assertFalse(any(i["id"]==hinted_key for i in get("/api/items",200,True)["items"]))
                get("/api/items/"+hinted_key+"/publications",404,True)
                current_quote=dict(old_quote,search_id=finished["search"]["search_id"])
                post("/api/items",current_quote,201)
                post("/api/items",current_quote,201)
                self.assertEqual(sum(i["id"]==hinted_key for i in get("/api/items",200,True)["items"]),1)
                # A synchronous search interrupted before completion is also recoverable.
                sync_key=str(uuid.uuid4())
                post("/api/valuation-requests",dict(red_job,request_id=sync_key),202)
                sync_token=queue.begin_search(sync_key,identity["name"],identity["description"])
                self.assertIsNone(queue.claim_async_search())
                with store.connection() as conn:
                    conn.execute("""UPDATE auto_parts_valuation_queue SET
                        search_payload=jsonb_set(search_payload,'{started_at}','0'::jsonb)
                        WHERE id=%s""",(sync_key,))
                sync_claim=queue.claim_async_search()
                self.assertEqual(sync_claim[:2],(sync_key,identity["name"]))
                self.assertNotEqual(sync_claim[2],sync_token)
                current=next(j for j in get("/api/valuation-requests",200,True)["requests"] if j["id"]==sync_key)
                self.assertEqual(current["search"]["attempts"],2)
                self.assertFalse(queue.finish_search(sync_key,sync_token,200,fixture))
                self.assertTrue(queue.finish_search(sync_key,sync_claim[2],200,fixture))
                self.assertFalse(any(i["id"]==sync_key for i in get("/api/preview/items",200,True)["items"]))
                # A long history must not hide an older unresolved valuation.
                old_pending=str(uuid.uuid4())
                with store.connection() as conn:
                    conn.execute("""INSERT INTO auto_parts_valuation_queue
                        (id,photos,previews,status,created_at,updated_at)
                        VALUES (%s,%s::jsonb,'[]','pending','2000-01-01','2000-01-01')""",
                        (old_pending,json.dumps([photo])))
                    for _ in range(55):
                        conn.execute("""INSERT INTO auto_parts_valuation_queue
                            (id,photos,previews,status,created_at,updated_at)
                            VALUES (%s,%s::jsonb,'[]','completed','2001-01-01','2001-01-01')""",
                            (str(uuid.uuid4()),json.dumps([photo])))
                visible=get("/api/valuation-requests",200,True)["requests"]
                self.assertIn(old_pending,[j["id"] for j in visible if j["status"]=="pending"])
                self.assertIn(manual_key,[j["id"] for j in visible if j["status"]=="completed"])
                self.assertEqual(len([j for j in visible if j["status"]=="completed"]),50)
                # Keep the currently open draft available even outside its state's 50-row window.
                with store.connection() as conn:
                    conn.execute("UPDATE auto_parts_valuation_queue SET updated_at='2000-01-01' WHERE id=%s",(sync_key,))
                    for _ in range(55):
                        conn.execute("""INSERT INTO auto_parts_valuation_queue
                            (id,photos,previews,status,created_at,updated_at)
                            VALUES (%s,%s::jsonb,'[]','needs_review','2001-01-01','2001-01-01')""",
                            (str(uuid.uuid4()),json.dumps([photo])))
                self.assertNotIn(sync_key,[j["id"] for j in get("/api/valuation-requests",200,True)["requests"]])
                focus_path="/api/valuation-requests?focus="+sync_key
                get(focus_path,401)
                focused=next(j for j in get(focus_path,200,True)["requests"] if j["id"]==sync_key)
                self.assertEqual(focused["search"]["state"],"needs_review")
                self.assertNotIn("token",focused["search"])
                get("/api/valuation-requests?focus=invalid",400,True)
                post("/api/logout",{},200)
                self.assertFalse(get("/api/session",200,True)["admin"])
                get("/api/report",401,True)
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

if __name__ == "__main__":
    unittest.main()
