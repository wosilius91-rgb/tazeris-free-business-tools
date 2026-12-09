"""Recognition lifecycle and explicit approval using disposable local PostgreSQL.

Provider results are synthetic fixtures. These tests never call an AI service or
use a customer's photos, prices, contacts, inventory, or external listings.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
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
import auto_parts_valuation_queue as queue
import auto_parts_storage as store
from auto_parts_domain import owner_prices


def result(**changes):
    value=dict(name="TESTINĖ nešiojama racija",description="Izoliuoto testo radijo ryšio įrenginys.",
               market=40,pricing_state="priced",kind="part",confidence=.9,condition="used",
               sources=[{"url":"https://example.lt/sintetinis-skelbimas","price":40,
                         "title":"Tik sintetinis palyginimas","verified_by":"not-trusted","admin_confirmed":True,
                         "currency":"EUR","condition":"used","active":True,"identity_match":"exact",
                         "source":"product_page","evidence":"jsonld_offer","verified":True,
                         "observed_at":datetime.now(timezone.utc).isoformat()}])
    value.update(changes)
    return value


class RecognitionRules(unittest.TestCase):
    def test_dispatch_checks_lease_again_after_database_round_trip(self):
        from unittest.mock import MagicMock
        key=str(uuid.uuid4())
        token=str(uuid.uuid4())
        started=1000.0
        connection=MagicMock()
        connection.__enter__.return_value.execute.return_value.fetchone.return_value=(started,)
        claim={"id":key,"token":token,"edit_revision":0}
        for check in (lambda: queue.recognition_claim_current(claim),
                      lambda: queue.search_claim_current(key,"Testinis OEM",token)):
            for elapsed,expected in ((179,True),(180,False),(181,False)):
                with self.subTest(check=check,elapsed=elapsed), \
                     patch.object(store,"connection",return_value=connection), \
                     patch.object(queue,"initialize"), \
                     patch("time.time",side_effect=[started+179,started+elapsed]):
                    self.assertIs(check(),expected)

    def test_completion_checks_lease_again_after_inventory_lookup(self):
        from unittest.mock import MagicMock
        key=str(uuid.uuid4())
        token=str(uuid.uuid4())
        started=1000.0
        recognition={"state":"running","token":token,"started_at":started,"edit_revision":0}
        search={"state":"evaluating","token":token,"started_at":started,"name":"Testinis OEM"}
        for row,finish in (
            (("pending",None,recognition,0,None),
             lambda: queue.finish_recognition(key,token,error="Testinis sutrikimas",retryable=True)),
            (("needs_review",None,search),
             lambda: queue.finish_search(key,token,200,{"prices":[],"candidates":[]})),
        ):
            for elapsed in (180,181):
                with self.subTest(finish=finish,elapsed=elapsed):
                    connection=MagicMock()
                    conn=connection.__enter__.return_value
                    first=MagicMock()
                    first.fetchone.return_value=row
                    second=MagicMock()
                    second.fetchone.return_value=None
                    conn.execute.side_effect=[first,second]
                    with patch.object(store,"connection",return_value=connection), \
                         patch.object(queue,"initialize"), \
                         patch("time.time",side_effect=[started+179,started+elapsed]):
                        self.assertFalse(finish())
                    self.assertEqual(conn.execute.call_count,2)

    def test_manual_search_runs_while_photo_provider_is_busy(self):
        import auto_parts_server as server
        stop=threading.Event()
        started=threading.Event()
        release=threading.Event()
        submitted=threading.Event()
        searched=threading.Event()
        def recognition(_lookup):
            if started.is_set():
                return False
            started.set()
            release.wait(10)
            return True
        def search(_lookup):
            if submitted.is_set():
                searched.set()
            return False
        with patch.object(queue,"process_recognition",side_effect=recognition), \
                patch.object(queue,"process_async_search",side_effect=search):
            workers=[threading.Thread(target=target,args=(stop,),daemon=True)
                     for target in (server.run_private_recognition_worker,server.run_private_search_worker)]
            for worker in workers:
                worker.start()
            try:
                self.assertTrue(started.wait(3))
                submitted.set()
                server.wake_private_workers()
                self.assertTrue(searched.wait(3),"Manual search must not wait for image recognition")
                self.assertFalse(release.is_set())
            finally:
                stop.set()
                release.set()
                server.wake_private_workers()
                for worker in workers:
                    worker.join(3)
            self.assertTrue(all(not worker.is_alive() for worker in workers))

    def test_reserve_valuation_does_not_mix_foreign_market_prices(self):
        local = {"url":"https://example.lt/offer/1","price":80,"verified_by":"chatgpt_original_listing"}
        second = {"url":"https://example.lt/offer/2","price":120,"verified_by":"chatgpt_original_listing"}
        data = {"name":"Test","description":"Test","sources":[local,second]}
        self.assertEqual(queue.valuation(data)["market"],100)
        for changes in ({"url":"https://example.com/offer/2"},{"currency":"GBP"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                queue.valuation(dict(data,sources=[local,dict(second,**changes)]))

    def test_reserve_valuation_demotes_excessive_price_dispersion(self):
        first = {"url":"https://example.lt/offer/1","price":80,"verified_by":"chatgpt_original_listing"}
        second = {"url":"https://example.lt/offer/2","price":200,"verified_by":"chatgpt_original_listing"}
        data = {"name":"Test","description":"Test"}
        # Exactly 2.5 times remains consistent with the immediate path.
        boundary = queue.valuation(dict(data,sources=[first,second]))
        self.assertEqual((boundary["market"],boundary["quick"]),(140,112))
        second = dict(second,price=200.01)
        for sources in ([first,second],[second,first]):
            with self.subTest(sources=sources):
                draft = queue.valuation(dict(data,sources=sources))
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"],"needs_price")
                self.assertEqual(len(draft["sources"]),2)
                self.assertIn("Kaina nepatvirtinta",draft["notice"])

    def test_admin_comparable_quote_rejects_excessive_dispersion(self):
        from auto_parts_domain import validate_valuation
        first = {"url":"https://example.lt/offer/1","price":80,"admin_confirmed":True}
        second = {"url":"https://example.lt/offer/2","price":200,"admin_confirmed":True}
        self.assertEqual(validate_valuation(140,112,[first,second]),(14000,11200))
        for sources in ([first,dict(second,price=200.01)],[dict(second,price=200.01),first]):
            with self.subTest(sources=sources), self.assertRaisesRegex(ValueError,"labai skiriasi"):
                validate_valuation(140.01,112.01,sources)
        # Explicit owner prices are a separate route, not a verified estimate.
        self.assertEqual(owner_prices(140.01,112.01),(14001,11201))

    def test_partial_identification_and_twenty_percent_default(self):
        value=queue.recognition_draft(result(quick=39))
        self.assertEqual((value["market"],value["quick"]),(40,32))
        self.assertFalse({"admin_confirmed","verified_by"}&value["sources"][0].keys())
        value=queue.recognition_draft(result(market=None,pricing_state="needs_price",sources=[]))
        self.assertEqual(value["name"],result()["name"])
        self.assertTrue(value["description"])
        self.assertEqual(value["pricing_state"],"needs_price")
        self.assertIsNone(value["market"])
        self.assertIsNone(value["quick"])
        ungrounded=queue.recognition_draft(result(market=500,sources=[]))
        self.assertIsNone(ungrounded["market"])
        self.assertEqual(ungrounded["pricing_state"],"needs_price")
        self.assertEqual(owner_prices(45,33),(4500,3300))
        for prices in ((0,0),(10,11),(True,1),(10,None)):
            with self.subTest(prices=prices), self.assertRaises(ValueError):
                owner_prices(*prices)

    def test_missing_identity_metadata_cannot_confirm_automatic_prices(self):
        complete = result()
        self.assertEqual(queue.recognition_draft(complete)["market"], 40)
        for field in ("condition", "confidence"):
            with self.subTest(field=field):
                incomplete = dict(complete)
                del incomplete[field]
                draft = queue.recognition_draft(incomplete)
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertEqual(draft["name"], complete["name"])
                self.assertEqual(draft["comparable_count"], 1)
                self.assertIn("nepatvirtinta", draft["notice"])

    def test_foreign_original_offer_and_fx_evidence_cannot_price_local_draft(self):
        from auto_parts_market import ECB_URL
        source = dict(result()["sources"][0], url="https://radio-store.co.uk/products/scc3", price=100,
                      original_price=84, original_currency="GBP", exchange_rate="0.84",
                      exchange_rate_date=datetime.now(timezone.utc).date().isoformat(),
                      exchange_rate_source=ECB_URL, exchange_rate_basis="foreign_units_per_eur")
        draft = queue.recognition_draft(result(market=100, sources=[source]))
        self.assertIsNone(draft["market"])
        self.assertIsNone(draft["quick"])
        self.assertEqual(draft["comparable_count"], 0)
        self.assertEqual(draft["sources"], [])
        local = result()["sources"][0]
        mixed = queue.recognition_draft(result(market=70, sources=[local, source]))
        self.assertIsNone(mixed["market"])
        self.assertEqual([entry["url"] for entry in mixed["sources"]], [local["url"]])
        valid = queue.recognition_draft(result(market=40, sources=[local, source]))
        self.assertEqual((valid["market"], valid["quick"]), (40, 32))
        self.assertEqual([entry["url"] for entry in valid["sources"]], [local["url"]])
        for changes in ({"verified": False}, {"source": "search_snippet"}, {"active": False},
                        {"currency": "GBP"}, {"exchange_rate": "0.5"}, {"identity_match": "guess"},
                        {"url": "https://127.0.0.1/private"}):
            with self.subTest(changes=changes):
                rejected = queue.recognition_draft(result(market=100, sources=[dict(source, **changes)]))
                self.assertIsNone(rejected["market"])
                self.assertIsNone(rejected["quick"])
                self.assertEqual(rejected["name"], result()["name"])


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"),"isolated test database not configured")
class RecognitionPostgres(unittest.TestCase):
    def setUp(self):
        from psycopg import sql
        self.url=os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed=urlparse(self.url)
        if parsed.hostname not in ("127.0.0.1","localhost") or parsed.path!="/auto_parts_test":
            raise RuntimeError("Refusing non-local test database")
        self.base=patch.dict(os.environ,{"AUTO_PARTS_DATABASE_URL":self.url,
            "AUTO_PARTS_SESSION_SECRET":"recognition-fixture-secret-"*3,
            "AUTO_PARTS_PUBLIC_ORIGIN":"https://tazeris-auto-parts.onrender.com",
            "AUTO_PARTS_WEBSITE_PUBLIC":"0"})
        self.base.start()
        self.schema="recognition_fixture_"+uuid.uuid4().hex
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        sep="&" if "?" in self.url else "?"
        self.scope=patch.dict(os.environ,{"AUTO_PARTS_DATABASE_URL":self.url+sep+"options=-csearch_path%3D"+self.schema})
        self.scope.start()
        store.initialize()
        raw=BytesIO()
        Image.new("RGB",(20,20),"blue").save(raw,"PNG")
        self.image=raw.getvalue()
        self.photo="/api/image/"+store.put_image(self.image,"image/png")

    def tearDown(self):
        from psycopg import sql
        self.scope.stop()
        try:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.base.stop()

    def upload(self,hint=""):
        key=str(uuid.uuid4())
        initial=queue.enqueue_details(key,[self.photo],hint)
        self.assertEqual(initial["recognition"]["state"],"pending")
        return key

    def job(self,key):
        return next(x for x in queue.list_requests(key) if x["id"]==key)

    def approval(self,key,**changes):
        job=self.job(key)
        draft=job["draft"]
        value={k:draft[k] for k in ("review_id","name","description","market","quick")}
        value["edit_revision"]=job["edit_revision"]
        value.update(changes)
        return value

    def test_manual_car_upload_does_not_dispatch_or_publish(self):
        key=str(uuid.uuid4())
        initial=queue.enqueue_details(key,[self.photo],"Testinis Golf 2004",mode="manual_car")
        self.assertEqual(initial["status"],"needs_review")
        self.assertEqual(initial["identity"]["kind"],"car")
        self.assertNotIn("recognition",initial)
        self.assertNotIn("search",initial)
        self.assertEqual(queue.enqueue_details(key,[self.photo],"Testinis Golf 2004",mode="manual_car"),initial)
        with self.assertRaises(store.InventoryConflict):
            queue.enqueue_details(key,[self.photo],"Testinis Golf 2004",mode="search")
        self.assertIsNone(queue.claim_recognition())
        self.assertEqual(store.list_items(),[])
        self.assertEqual(self.job(key)["identity"]["kind"],"car")
        queue.save_draft(key,dict(name="Testinis Golf 2004",description="Būklę patikrino savininkas",
            market=800,quick=700,kind="car",purchase_cost="500",purchased_on="2026-12-09",
            edit_revision=initial["edit_revision"]))
        self.assertEqual(store.list_items(),[])
        payload=self.approval(key,kind="car",purchase_cost="500",purchased_on="2026-12-09")
        store.approve_valuation(key,payload)
        self.assertTrue(store.approve_valuation(key,payload)["duplicate"])
        self.assertEqual(len(store.list_items()),1)
        self.assertEqual(store.list_items()[0]["kind"],"car")

    def test_reserve_export_and_results_skip_active_recognition_and_owner_edits(self):
        running=self.upload()
        claim=queue.claim_recognition(running)
        self.assertIsNotNone(claim)
        pending=self.upload()
        with store.connection() as conn:
            self.assertEqual(str(queue.reserve_export_candidate(conn)[0]),pending)
        self.assertFalse(queue.apply_one({"id":running,"status":"needs_review","note":"Synthetic late reserve"}))
        self.assertEqual(self.job(running)["recognition"]["state"],"running")
        self.assertTrue(queue.apply_one({"id":pending,"status":"needs_review","note":"Synthetic reserve review"}))
        queue.enqueue_recognition(pending,self.job(pending)["edit_revision"])
        with store.connection() as conn:
            self.assertIsNone(queue.reserve_export_candidate(conn))
        self.assertFalse(queue.apply_one({"id":pending,"status":"needs_review","note":"Synthetic stale reserve"}))
        self.assertEqual(self.job(pending)["recognition"]["state"],"pending")
        self.assertEqual(store.list_items(),[])

    def test_reserve_export_and_results_skip_legacy_dual_search(self):
        key=self.upload()
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET search_payload=%s::jsonb WHERE id=%s",
                         (json.dumps({"state":"queued","name":"Synthetic OEM"}),key))
            self.assertIsNone(queue.reserve_export_candidate(conn))
        self.assertFalse(queue.apply_one({"id":key,"status":"needs_review","note":"Synthetic stale reserve"}))
        self.assertEqual(self.job(key)["search"]["name"],"Synthetic OEM")
        self.assertEqual(store.list_items(),[])

    def test_owner_hint_queues_only_private_search_without_recognition_account(self):
        key=str(uuid.uuid4())
        initial=queue.enqueue_details(key,[self.photo],"Testinis OEM 123")
        self.assertEqual(initial["status"],"needs_review")
        self.assertEqual(initial["identity"]["name"],"Testinis OEM 123")
        self.assertNotIn("recognition",initial)
        self.assertIsNone(queue.claim_recognition(key))
        repeated=queue.enqueue_details(key,[self.photo],"Kitas modelis")
        self.assertEqual(repeated["search"]["search_id"],initial["search"]["search_id"])
        self.assertEqual(repeated["identity"],initial["identity"])
        self.assertTrue(queue.process_async_search(lambda name, **_:(200,{"prices":[],"candidates":[],"notice":name})))
        job=self.job(key)
        self.assertEqual(job["search"]["state"],"needs_review")
        self.assertEqual(job["search"]["notice"],"Testinis OEM 123")
        self.assertIsNone(job["recognition"])
        self.assertEqual(store.list_items(),[])
        # Explicit recognition remains available, independently of manual search.
        retry=queue.enqueue_recognition(key,job["edit_revision"])
        self.assertEqual(retry["recognition"]["state"],"pending")
        self.assertIsNone(self.job(key)["search"])
        self.assertIsNotNone(queue.claim_recognition(key))

    def test_private_worker_passes_live_permission_to_lookup(self):
        key=str(uuid.uuid4())
        queue.enqueue_details(key,[self.photo],"Testinis OEM 123")
        def lookup(name, *, permission):
            self.assertTrue(permission())
            queue.reject(key,self.job(key)["edit_revision"])
            self.assertFalse(permission())
            return 200,{"prices":[{"price":75}],"candidates":[]}
        self.assertTrue(queue.process_async_search(lookup))
        self.assertEqual(self.job(key)["status"],"rejected")
        self.assertEqual(store.list_items(),[])

    def test_cancelled_or_replaced_manual_search_never_dispatches_stale_query(self):
        for action in ("reject","replace"):
            with self.subTest(action=action):
                key=str(uuid.uuid4())
                queue.enqueue_details(key,[self.photo],"Testinis OEM 123")
                lease=queue.claim_async_search()
                self.assertEqual(lease[0],key)
                self.assertTrue(queue.search_claim_current(*lease))
                revision=self.job(key)["edit_revision"]
                if action=="reject":
                    queue.reject(key,revision)
                else:
                    queue.enqueue_search(key,"Kitas OEM 456","",revision)
                self.assertFalse(queue.search_claim_current(*lease))
                with patch.object(queue,"claim_async_search",return_value=lease), patch.object(queue,"finish_search") as finish:
                    from unittest.mock import Mock
                    lookup=Mock()
                    self.assertTrue(queue.process_async_search(lookup))
                    lookup.assert_not_called()
                    finish.assert_not_called()
                if action=="replace":
                    self.assertTrue(queue.process_async_search(lambda name, **_:(200,{"prices":[],"candidates":[],"notice":name})))
                    self.assertEqual(self.job(key)["search"]["notice"],"Kitas OEM 456")
                self.assertEqual(store.list_items(),[])

    def test_explicit_mode_migration_preserves_legacy_retries_without_reinterpreting_them(self):
        key=str(uuid.uuid4())
        original=queue.enqueue_details(key,[self.photo],"Testinis senas OEM")
        with store.connection() as conn:
            conn.execute("ALTER TABLE auto_parts_valuation_queue DROP COLUMN upload_intent")
        repeated=queue.enqueue_details(key,[self.photo],"Kitas pavadinimas")
        self.assertEqual(repeated["search"]["search_id"],original["search"]["search_id"])
        self.assertEqual(repeated["identity"],original["identity"])
        with store.connection() as conn:
            self.assertIsNone(conn.execute("SELECT upload_intent FROM auto_parts_valuation_queue WHERE id=%s",(key,)).fetchone()[0])
        with self.assertRaises(store.InventoryConflict):
            queue.enqueue_details(key,[self.photo],"Testinis senas OEM",mode="recognition")
        self.assertIsNone(self.job(key)["recognition"])
        self.assertEqual(self.job(key)["search"]["search_id"],original["search"]["search_id"])

    def test_racing_explicit_actions_keep_one_immutable_upload_intent(self):
        key=str(uuid.uuid4())
        start=threading.Barrier(2)
        def submit(mode):
            start.wait(timeout=5)
            try:
                queue.enqueue_details(key,[self.photo],"Testinis OEM",mode=mode)
                return mode
            except store.InventoryConflict:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(submit,("recognition","search")))
        self.assertEqual(sum(mode is not None for mode in results),1)
        mode=next(mode for mode in results if mode is not None)
        job=self.job(key)
        self.assertEqual(job["recognition"] is not None,mode=="recognition")
        self.assertEqual(job["search"] is not None,mode=="search")
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT upload_intent FROM auto_parts_valuation_queue WHERE id=%s",(key,)).fetchone()[0],
                             {"mode":mode,"hint":"Testinis OEM"})
        self.assertEqual(len(queue.list_requests()),1)
        self.assertEqual(store.list_items(),[])

    def test_legacy_dual_queue_prefers_manual_search(self):
        key=str(uuid.uuid4())
        initial=queue.enqueue_details(key,[self.photo],"Testinis OEM 456")
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=%s::jsonb WHERE id=%s",
                         (json.dumps(queue.new_recognition("Testinis OEM 456")),key))
        self.assertIsNone(queue.claim_recognition(key))
        job=self.job(key)
        self.assertIsNone(job["recognition"])
        self.assertEqual(job["search"]["search_id"],initial["search"]["search_id"])
        self.assertEqual(job["edit_revision"],initial["edit_revision"])
        self.assertEqual(store.list_items(),[])

    def test_legacy_leased_recognition_cannot_replace_manual_search(self):
        key=str(uuid.uuid4())
        initial=queue.enqueue_details(key,[self.photo],"Testinis OEM 789")
        legacy=queue.new_recognition("Testinis OEM 789")
        legacy.update(state="running",attempts=1,token="old-lease",started_at=0,
                      edit_revision=initial["edit_revision"])
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=%s::jsonb WHERE id=%s",
                         (json.dumps(legacy),key))
        self.assertFalse(queue.finish_recognition(key,"old-lease",result()))
        self.assertFalse(queue.finish_recognition(key,"old-lease",error="late failure"))
        self.assertEqual(self.job(key)["search"]["search_id"],initial["search"]["search_id"])
        self.assertIsNone(queue.claim_recognition(key))
        job=self.job(key)
        self.assertIsNone(job["recognition"])
        self.assertIsNone(job["draft"])
        self.assertEqual(job["edit_revision"],initial["edit_revision"])
        self.assertEqual(store.list_items(),[])

    def test_explicit_recognition_replaces_legacy_duplicate_not_reuses_it(self):
        key=str(uuid.uuid4())
        initial=queue.enqueue_details(key,[self.photo],"Testinis OEM 987")
        legacy=queue.new_recognition("Testinis OEM 987")
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=%s::jsonb WHERE id=%s",
                         (json.dumps(legacy),key))
        retry=queue.enqueue_recognition(key,initial["edit_revision"])
        self.assertNotEqual(retry["recognition"]["job_id"],legacy["job_id"])
        self.assertEqual(retry["edit_revision"],initial["edit_revision"]+1)
        self.assertIsNone(self.job(key)["search"])
        self.assertIsNotNone(queue.claim_recognition(key))
        self.assertEqual(store.list_items(),[])

    def test_no_inventory_until_explicit_editable_approval_and_duplicate_race(self):
        key=self.upload()
        claim=queue.claim_recognition()
        self.assertEqual(claim["photos"],[self.photo])
        self.assertTrue(claim["previews"])
        self.assertEqual(self.job(key)["recognition"]["state"],"running")
        self.assertNotIn("token",self.job(key)["recognition"])
        self.assertIsNone(queue.claim_recognition())
        self.assertTrue(queue.finish_recognition(key,claim["token"],result()))
        job=self.job(key)
        self.assertEqual((job["status"],job["recognition"]["state"]),("ready","ready"))
        self.assertTrue(job["draft"]["sources"])
        self.assertFalse({"admin_confirmed","verified_by"}&job["draft"]["sources"][0].keys())
        self.assertEqual(store.list_items(),[])
        changes=self.approval(key,market=45,quick=33,name="Savininko patikslinta racija")
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts=list(pool.map(lambda _:store.approve_valuation(key,changes),range(2)))
        self.assertEqual(sum(r["duplicate"] for r in receipts),1)
        item=store.list_items()[0]
        self.assertEqual(len(store.list_items()),1)
        self.assertEqual((item["market"],item["quick"]),(45,33))
        self.assertEqual(item["photos"],[self.photo])
        self.assertTrue(item["user_price_override"])
        self.assertEqual(item["valuation_method"],"owner_confirmed")
        # A changed identity and price must not inherit the original quote evidence.
        self.assertEqual(item["sources"],[])
        self.assertIsNone(item["suggested_market"])
        self.assertIsNone(item["suggested_quick"])
        self.assertEqual(item["suggestion_pricing_state"],"needs_price")
        self.assertEqual(self.job(key)["status"],"completed")
        self.assertFalse(queue.finish_recognition(key,claim["token"],result(market=500)))
        with self.assertRaises(store.InventoryConflict):
            store.approve_valuation(key,dict(changes,quick=34))

    def test_identification_survives_no_prices_and_owner_can_enter_final_prices(self):
        key=self.upload()
        self.assertTrue(queue.process_recognition(lambda _:result(market=None,pricing_state="needs_price",sources=[])))
        job=self.job(key)
        self.assertEqual(job["draft"]["pricing_state"],"needs_price")
        self.assertTrue(job["draft"]["name"])
        self.assertTrue(job["draft"]["description"])
        with self.assertRaises(ValueError): store.approve_valuation(key,self.approval(key))
        store.approve_valuation(key,self.approval(key,market=25,quick=18))
        item=store.list_items()[0]
        self.assertEqual(item["sources"],[])
        self.assertIsNone(item["suggested_market"])
        self.assertEqual((item["market"],item["quick"]),(25,18))

    def test_manual_edit_retry_and_reject_fence_old_worker_results(self):
        key=self.upload()
        claim=queue.claim_recognition()
        queue.edit_identity(key,"Savininko pavadinimas","Patikslintas aprašymas",expected_revision=0)
        self.assertFalse(queue.finish_recognition(key,claim["token"],result()))
        self.assertEqual(self.job(key)["identity"]["name"],"Savininko pavadinimas")
        self.assertIsNone(queue.claim_recognition())
        retry=queue.enqueue_recognition(key,self.job(key)["edit_revision"])
        self.assertEqual(retry["recognition"]["state"],"pending")
        claim=queue.claim_recognition()
        queue.reject(key,self.job(key)["edit_revision"])
        self.assertFalse(queue.finish_recognition(key,claim["token"],result()))
        self.assertEqual(store.list_items(),[])
        self.assertEqual(self.job(key)["status"],"rejected")

    def test_legacy_insert_cannot_bypass_pending_or_running_recognition(self):
        key=self.upload()
        payload=dict(name="Testinė detalė",description="Izoliuotas testas.",
                     market=40,quick=32,kind="part",status="available",
                     photo=self.photo,photos=[self.photo],sources=[])
        with self.assertRaises(store.InventoryConflict):
            store.insert_item(payload,request_id=key,edit_revision=self.job(key)["edit_revision"])
        self.assertEqual(store.list_items(),[])
        # Old pending uploads predate the recognition_payload column and have
        # no token or search ID. They still require private review, including
        # clients which omit the optional revision fence.
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=NULL WHERE id=%s",(key,))
        self.assertEqual(self.job(key)["status"],"pending")
        self.assertIsNone(self.job(key)["recognition"])
        with self.assertRaises(store.InventoryConflict):
            store.insert_item(payload,request_id=key)
        self.assertEqual(store.list_items(),[])
        claim=queue.claim_recognition(target_id=key)
        self.assertIsNotNone(claim)
        with self.assertRaises(store.InventoryConflict):
            store.insert_item(payload,request_id=key,edit_revision=self.job(key)["edit_revision"])
        self.assertEqual(store.list_items(),[])
        self.assertTrue(queue.finish_recognition(key,claim["token"],result()))
        approval=self.approval(key,market=40,quick=32)
        self.assertFalse(store.approve_valuation(key,approval)["duplicate"])
        self.assertTrue(store.approve_valuation(key,approval)["duplicate"])
        self.assertEqual(len(store.list_items()),1)

    def test_owner_partial_draft_preserves_prices_and_cancels_stale_recognition(self):
        key=self.upload()
        old=queue.claim_recognition()
        fields=dict(name="Savininko patikslinta detalė",description="Matomi požymiai, modelis nežinomas.",
                    market=None,quick=None,edit_revision=0)
        saved=queue.save_draft(key,fields)
        self.assertTrue(saved["draft"]["owner_prepared"])
        self.assertEqual(saved["draft"]["pricing_state"],"needs_price")
        self.assertFalse(queue.finish_recognition(key,old["token"],result()))
        with self.assertRaises(store.InventoryConflict): queue.save_draft(key,fields)
        second=queue.save_draft(key,dict(fields,market=29,quick=23,edit_revision=saved["edit_revision"]))
        self.assertEqual((second["draft"]["market"],second["draft"]["quick"]),(29,23))
        self.assertEqual(second["draft"]["sources"],[])
        self.assertEqual(store.list_items(),[])
        store.approve_valuation(key,self.approval(key))
        self.assertEqual((store.list_items()[0]["market"],store.list_items()[0]["quick"]),(29,23))

    def test_owner_draft_keeps_evidence_only_for_unchanged_quote(self):
        for changes in (dict(market=42,quick=31), dict(quick=31),
                        dict(description="Kita komplektacija"), dict(name="Visai kitas daiktas")):
            with self.subTest(changes=changes):
                key=self.upload()
                self.assertTrue(queue.process_recognition(lambda _:result()))
                job=self.job(key)
                data={k:job["draft"][k] for k in ("name","description","market","quick")}
                data["edit_revision"]=job["edit_revision"]
                self.assertTrue(job["draft"]["sources"])
                saved=queue.save_draft(key,data)
                self.assertEqual(saved["draft"]["sources"],job["draft"]["sources"])
                changed=queue.save_draft(key,dict(data,**changes,edit_revision=saved["edit_revision"]))
                self.assertEqual(changed["draft"]["sources"],[])
                self.assertFalse(changed["draft"].get("reviewed_by_admin",False))
                self.assertEqual(store.list_items(),[])

    def test_category_change_invalidates_previously_reviewed_evidence(self):
        key=self.upload()
        fields=dict(name="Testinė prekė",description="Testinis palyginimas.",
                    market=100,quick=80,kind="part",edit_revision=0)
        sources=[dict(url="https://example.lt/listing-"+str(i),price=price,
                      admin_confirmed=True,currency="EUR")
                 for i,price in enumerate((99,101))]
        saved=queue.save_draft(key,dict(fields,sources=sources))
        self.assertTrue(saved["draft"]["reviewed_by_admin"])
        unchanged=queue.save_draft(key,dict(fields,edit_revision=saved["edit_revision"]))
        self.assertEqual(len(unchanged["draft"]["sources"]),2)
        changed=queue.save_draft(key,dict(fields,kind="car",edit_revision=unchanged["edit_revision"]))
        self.assertEqual(changed["draft"]["kind"],"car")
        self.assertEqual(changed["draft"]["sources"],[])
        self.assertFalse(changed["draft"].get("reviewed_by_admin",False))
        self.assertEqual(self.job(key)["draft"]["sources"],[])
        self.assertEqual(store.list_items(),[])

    def test_category_change_at_approval_discards_old_quote_evidence(self):
        key=self.upload()
        fields=dict(name="Testinė prekė",description="Testinis palyginimas.",
                    market=100,quick=80,kind="part",edit_revision=0)
        sources=[dict(url="https://example.lt/listing-"+str(i),price=price,
                      admin_confirmed=True,currency="EUR")
                 for i,price in enumerate((99,101))]
        saved=queue.save_draft(key,dict(fields,sources=sources))
        self.assertTrue(saved["draft"]["reviewed_by_admin"])
        self.assertEqual(store.list_items(),[])
        approval=self.approval(key,kind="car")
        store.approve_valuation(key,approval)
        item=store.list_items()[0]
        self.assertEqual(item["kind"],"car")
        self.assertEqual((item["market"],item["quick"]),(100,80))
        self.assertEqual(item["sources"],[])
        self.assertIsNone(item["suggested_market"])
        self.assertIsNone(item["suggested_quick"])
        self.assertEqual(item["suggestion_pricing_state"],"needs_price")
        self.assertTrue(store.approve_valuation(key,approval)["duplicate"])
        self.assertEqual(len(store.list_items()),1)

    def test_owner_confirmed_comparables_survive_private_save_and_approval(self):
        key=self.upload()
        fields=dict(name="Testinė detalė",description="Testinis palyginimas.",
                    market=100,quick=80,edit_revision=0)
        sources=[dict(url="https://example.lt/listing-"+str(i),price=price,
                      admin_confirmed=True,currency="EUR")
                 for i,price in enumerate((99,101))]
        with self.assertRaises(ValueError):
            queue.save_draft(key,dict(fields,sources=[dict(sources[0],admin_confirmed=False),sources[1]]))
        with self.assertRaises(ValueError):
            queue.save_draft(key,dict(fields,market=90,sources=sources))
        saved=queue.save_draft(key,dict(fields,sources=sources))
        self.assertTrue(saved["draft"]["reviewed_by_admin"])
        self.assertEqual([x["price"] for x in self.job(key)["draft"]["sources"]],[99,101])
        self.assertEqual(store.list_items(),[])
        revised=queue.save_draft(key,dict(fields,market=95,quick=76,edit_revision=saved["edit_revision"]))
        self.assertEqual(revised["draft"]["sources"],[])
        self.assertFalse(revised["draft"].get("reviewed_by_admin",False))
        restored=queue.save_draft(key,dict(fields,sources=sources,edit_revision=revised["edit_revision"]))
        self.assertEqual(store.list_items(),[])
        store.approve_valuation(key,self.approval(key))
        self.assertEqual([x["price"] for x in store.list_items()[0]["sources"]],[99,101])

    def test_owner_draft_reloads_acquisition_and_preserves_older_client_fields(self):
        key=self.upload()
        fields=dict(name="Testinis automobilis",description="Izoliuoto testo automobilio juodraštis.",
                    market=1500,quick=1200,edit_revision=0)
        saved=queue.save_draft(key,dict(fields,kind="car",purchase_cost="1050.45",purchased_on="2026-12-03"))
        for draft in (saved["draft"],self.job(key)["draft"]):
            self.assertEqual((draft["kind"],draft["purchase_cost_cents"],draft["purchased_on"]),
                             ("car",105045,"2026-12-03"))
            self.assertNotIn("purchase_cost",draft)
        # A previous UI version knows only the text and two selling prices.
        legacy=queue.save_draft(key,dict(fields,description="Patikslintas testinis aprašymas.",
                                       edit_revision=saved["edit_revision"]))
        reloaded=self.job(key)
        self.assertEqual(reloaded["edit_revision"],legacy["edit_revision"])
        self.assertEqual((reloaded["draft"]["kind"],reloaded["draft"]["purchase_cost_cents"],
                          reloaded["draft"]["purchased_on"]),("car",105045,"2026-12-03"))
        self.assertEqual(store.list_items(),[])

    def test_repricing_keeps_actual_acquisition_after_reopening(self):
        for synchronous in (False,True):
            with self.subTest(synchronous=synchronous):
                key=self.upload()
                fields=dict(name="Testinis automobilis",description="Testinis juodraštis.",
                            market=1500,quick=1200,edit_revision=0)
                saved=queue.save_draft(key,dict(fields,kind="car",purchase_cost="1050.45",purchased_on="2026-12-03"))
                if synchronous:
                    queue.begin_search(key,fields["name"],fields["description"],saved["edit_revision"])
                else:
                    queue.enqueue_search(key,fields["name"],fields["description"],saved["edit_revision"])
                job=self.job(key)
                self.assertIsNone(job["draft"])
                self.assertEqual((job["identity"]["kind"],job["identity"]["purchase_cost_cents"],job["identity"]["purchased_on"]),
                                 ("car",105045,"2026-12-03"))
                self.assertNotIn("market",job["identity"])
                # An older client can save new prices without clearing the facts.
                revised=queue.save_draft(key,dict(fields,market=1400,quick=1120,edit_revision=job["edit_revision"]))
                self.assertEqual((revised["draft"]["kind"],revised["draft"]["purchase_cost_cents"],revised["draft"]["purchased_on"]),
                                 ("car",105045,"2026-12-03"))
                self.assertEqual(revised["draft"]["sources"],[])
                self.assertEqual(store.list_items(),[])

    def test_recognition_retry_preserves_owner_category_and_cost_on_disagreement(self):
        for repriced in (False,True):
            with self.subTest(repriced=repriced):
                key=self.upload()
                fields=dict(name="Testinis automobilis",description="Testinis juodraštis.",
                            market=1500,quick=1200,edit_revision=0)
                saved=queue.save_draft(key,dict(fields,kind="car",purchase_cost="1050.45",purchased_on="2026-12-03"))
                if repriced:
                    queue.enqueue_search(key,fields["name"],fields["description"],saved["edit_revision"])
                # Repeated recognition must not turn a previously preserved
                # owner category into an untrusted provider prediction.
                for attempt in range(3):
                    with self.subTest(attempt=attempt):
                        queue.enqueue_recognition(key,self.job(key)["edit_revision"])
                        claim=queue.claim_recognition(target_id=key)
                        self.assertIsNotNone(claim)
                        self.assertTrue(queue.finish_recognition(key,claim["token"],result(kind="part")))
                        draft=self.job(key)["draft"]
                        self.assertEqual((draft["kind"],draft["purchase_cost_cents"],draft["purchased_on"]),
                                         ("car",105045,"2026-12-03"))
                        self.assertTrue(draft["owner_category_preserved"])
                        self.assertNotIn("owner_prepared",draft)
                        self.assertEqual(draft["pricing_state"],"needs_price")
                        self.assertIsNone(draft["market"])
                        self.assertIsNone(draft["quick"])
                        self.assertEqual(draft["sources"],[])
                        self.assertEqual(draft["comparable_count"],0)
                        self.assertIn("kategorija",draft["notice"])
                        self.assertEqual(store.list_items(),[])

    def test_owner_draft_cost_validation_and_explicit_clear(self):
        key=self.upload()
        fields=dict(name="Testinė dalis",description="Tik testinis juodraštis.",
                    market=30,quick=24,edit_revision=0)
        saved=queue.save_draft(key,dict(fields,kind="part",purchase_cost="0.00",purchased_on="2026-12-03"))
        self.assertEqual(self.job(key)["draft"]["purchase_cost_cents"],0)
        fields["edit_revision"]=saved["edit_revision"]
        for changes in (dict(kind="unknown"),dict(kind="part",purchase_cost="-1",purchased_on="2026-12-03"),
                        dict(kind="part",purchase_cost="10",purchased_on="2026-02-30"),
                        dict(kind="part",purchase_cost_cents=1000)):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                queue.save_draft(key,dict(fields,**changes))
            self.assertEqual(self.job(key)["edit_revision"],saved["edit_revision"])
        # Current UI always sends kind. Missing purchase_cost means the owner
        # cleared it; keeping the old zero-cost or date would invent an entry.
        cleared=queue.save_draft(key,dict(fields,kind="car"))
        for draft in (cleared["draft"],self.job(key)["draft"]):
            self.assertEqual(draft["kind"],"car")
            self.assertNotIn("purchase_cost_cents",draft)
            self.assertNotIn("purchased_on",draft)

    def test_transient_errors_are_bounded_and_expired_tokens_cannot_finish(self):
        class Temporary(Exception):
            user_message="Sintetinė laikina klaida"
            retryable=True
        def fail(_): raise Temporary("Never expose this provider debug detail")
        key=self.upload()
        for attempt in range(1,4):
            self.assertTrue(queue.process_recognition(fail))
            job=self.job(key)
            self.assertEqual(job["recognition"]["attempts"],attempt)
            self.assertEqual(job["recognition"]["state"],"pending" if attempt<3 else "error")
            self.assertIsNone(queue.claim_recognition())
            with store.connection() as conn:
                conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=recognition_payload || '{\"retry_after\":0}'::jsonb WHERE id=%s",(key,))
        self.assertEqual(store.list_items(),[])
        queue.enqueue_recognition(key,job["edit_revision"])
        old=queue.claim_recognition()
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=recognition_payload || '{\"started_at\":0}'::jsonb WHERE id=%s",(key,))
        replacement=queue.claim_recognition()
        self.assertNotEqual(old["token"],replacement["token"])
        self.assertFalse(queue.finish_recognition(key,old["token"],result()))
        self.assertTrue(queue.finish_recognition(key,replacement["token"],result()))

    def test_expired_leases_cannot_dispatch_or_finish_before_reclaim(self):
        key=self.upload()
        claim=queue.claim_recognition()
        self.assertTrue(queue.recognition_claim_current(claim))
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET recognition_payload=recognition_payload || '{\"started_at\":0}'::jsonb WHERE id=%s",(key,))
        self.assertFalse(queue.recognition_claim_current(claim))
        self.assertFalse(queue.finish_recognition(key,claim["token"],result()))
        self.assertFalse(queue.finish_recognition(key,claim["token"],error="Expired"))
        with patch.object(queue,"claim_recognition",return_value=claim):
            from unittest.mock import Mock
            recognise=Mock()
            self.assertTrue(queue.process_recognition(recognise))
            recognise.assert_not_called()
        replacement=queue.claim_recognition()
        self.assertNotEqual(claim["token"],replacement["token"])
        self.assertTrue(queue.finish_recognition(key,replacement["token"],result()))

        manual=str(uuid.uuid4())
        queue.enqueue_details(manual,[self.photo],"Testinis OEM 123")
        lease=queue.claim_async_search()
        self.assertEqual(lease[0],manual)
        self.assertTrue(queue.search_claim_current(*lease))
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET search_payload=search_payload || '{\"started_at\":0}'::jsonb WHERE id=%s",(manual,))
        self.assertFalse(queue.search_claim_current(*lease))
        self.assertFalse(queue.finish_search(manual,lease[2],200,{"prices":[],"candidates":[]}))
        with patch.object(queue,"claim_async_search",return_value=lease):
            from unittest.mock import Mock
            lookup=Mock()
            self.assertTrue(queue.process_async_search(lookup))
            lookup.assert_not_called()
        replacement=queue.claim_async_search()
        self.assertNotEqual(lease[2],replacement[2])
        self.assertTrue(queue.finish_search(manual,replacement[2],200,{"prices":[],"candidates":[]}))
        self.assertEqual(store.list_items(),[])

    def test_real_http_upload_poll_approve_keeps_auth_and_revision_guards(self):
        import auto_parts_api as api
        import auto_parts_auth as auth
        from auto_parts_server import Handler
        token=auth.issue_session()
        api.register_session(token)
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            def call(path,data=None,admin=True,origin=True):
                headers={}
                if admin: headers["Cookie"]="auto_parts_session="+token
                if data is not None:
                    headers["Content-Type"]="application/json"
                    if origin: headers["Origin"]="https://tazeris-auto-parts.onrender.com"
                client=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=10)
                try:
                    client.request("GET" if data is None else "POST",path,
                        None if data is None else json.dumps(data),headers)
                    response=client.getresponse()
                    raw=response.read()
                    return response.status,json.loads(raw)
                finally: client.close()
            status,uploaded=call("/api/upload",{"data":base64.b64encode(self.image).decode(),"mime":"image/png"})
            self.assertEqual(status,201)
            key=str(uuid.uuid4())
            status,initial=call("/api/valuation-requests",{"request_id":key,"photo":uploaded["photo"],"photos":[uploaded["photo"]]})
            self.assertEqual(status,202)
            self.assertEqual(initial["recognition"]["state"],"pending")
            self.assertTrue(queue.process_recognition(lambda _:result()))
            status,listing=call("/api/valuation-requests?focus="+key)
            self.assertEqual(status,200)
            ready=next(x for x in listing["requests"] if x["id"]==key)
            data=self.approval(key,market=50,quick=37)
            endpoint="/api/valuation-requests/"+key+"/approve"
            self.assertEqual(call(endpoint,data,admin=False)[0],401)
            self.assertEqual(call(endpoint,data,origin=False)[0],403)
            self.assertEqual(call(endpoint,dict(data,edit_revision=ready["edit_revision"]-1))[0],409)
            self.assertEqual(call(endpoint,dict(data,review_id=str(uuid.uuid4())))[0],409)
            self.assertEqual(call(endpoint,dict(data,sources=[]))[0],400)
            self.assertEqual(call("/api/items")[1]["items"],[])
            status,saved=call(endpoint,data)
            self.assertEqual(status,201)
            self.assertTrue(saved["approved"])
            self.assertEqual(call(endpoint,data)[0],200)
            self.assertEqual(call("/api/items",admin=False)[1],{"items":[]})
            item=call("/api/items")[1]["items"][0]
            self.assertEqual((item["market"],item["quick"]),(50,37))
            # The same public HTTP contract also keeps a manual partial draft
            # usable when a provider is not configured, without invented prices.
            cancelled_key=str(uuid.uuid4())
            call("/api/valuation-requests",{"request_id":cancelled_key,"photo":uploaded["photo"],"photos":[uploaded["photo"]]})
            # A legacy synchronous request may be superseded after claiming
            # its lease. It must not send the obsolete name externally.
            with patch.object(queue,"search_claim_current",return_value=False) as current, \
                 patch.object(Handler,"price_results") as lookup:
                status,_=call("/api/valuation-requests/"+cancelled_key+"/search",
                    {"name":"Testinis OEM 123","edit_revision":0})
                self.assertEqual(status,409)
                current.assert_called_once()
                lookup.assert_not_called()
            self.assertEqual(call("/api/items")[1]["items"][0]["market"],50)
            manual_key=str(uuid.uuid4())
            call("/api/valuation-requests",{"request_id":manual_key,"photo":uploaded["photo"],"photos":[uploaded["photo"]]})
            draft_path="/api/valuation-requests/"+manual_key+"/draft"
            proposal=dict(name="Patikslinta valdymo galvutė",description="Modelis nenustatytas.",market=None,quick=None,edit_revision=0)
            self.assertEqual(call(draft_path,proposal,admin=False)[0],401)
            self.assertEqual(call(draft_path,proposal,origin=False)[0],403)
            status,partial=call(draft_path,proposal)
            self.assertEqual(status,200)
            self.assertIsNone(partial["draft"]["market"])
            self.assertEqual(call(draft_path,proposal)[0],409)
            status,edited=call(draft_path,dict(proposal,market=29,quick=23,edit_revision=partial["edit_revision"]))
            self.assertEqual(status,200)
            self.assertEqual((edited["draft"]["market"],edited["draft"]["quick"]),(29,23))
            self.assertEqual(call("/api/valuation-requests/"+manual_key+"/approve",self.approval(manual_key))[0],201)
            self.assertEqual(len(call("/api/items")[1]["items"]),2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__=="__main__": unittest.main()
