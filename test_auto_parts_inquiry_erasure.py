"""Owner-initiated erasure using disposable PostgreSQL and the real HTTP handler.

Only synthetic customer records are created. No production connection, backup,
external delivery or automatic retention cleanup is used by these tests.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import http.server
import json
import os
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import uuid

import auto_parts_image_delivery as delivery
import auto_parts_inquiries as inquiries
import auto_parts_notifications as notifications
import auto_parts_storage as store
import auto_parts_valuation_queue as queue
import auto_parts_website as website
from test_auto_parts_inquiries import configuration, fixture, photo_fixture


ORIGIN = "https://autovalta.example.lt"
TOMBSTONE_FIELDS = {"id", "reference", "mode", "source", "status", "revision",
                    "created_at", "updated_at", "erased_at", "photos"}


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class InquiryErasurePostgresTests(unittest.TestCase):
    def setUp(self):
        from psycopg import sql
        self.url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(self.url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
            raise RuntimeError("Refusing non-local test database")
        self.base = patch.dict(os.environ, {
            "AUTO_PARTS_DATABASE_URL": self.url,
            "AUTO_PARTS_SESSION_SECRET": "synthetic-inquiry-erasure-secret-" * 3,
            "AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN, "AUTO_PARTS_WEBSITE_PUBLIC": "0"})
        self.base.start()
        self.schema = "inquiry_erasure_fixture_" + uuid.uuid4().hex
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.scope = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url +
            ("&" if "?" in self.url else "?") + "options=-csearch_path%3D" + self.schema})
        self.scope.start()
        self.settings = patch.object(website.settings, "read", return_value=configuration())
        self.settings.start()
        store.initialize()
        with store.connection() as conn:
            inquiries.initialize(conn)
            queue.initialize(conn)
            notifications.initialize(conn)
        delivery._CACHE.clear()

    def tearDown(self):
        from psycopg import sql
        delivery._CACHE.clear()
        self.settings.stop()
        self.scope.stop()
        try:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.base.stop()

    def data(self, **updates):
        return fixture(name="PRIVATE_SYNTHETIC_CLIENT", email="erase-fixture@example.lt",
                       vehicle="PRIVATE_SYNTHETIC_VEHICLE", place="PRIVATE_SYNTHETIC_PLACE",
                       notes="PRIVATE_SYNTHETIC_NOTES", **updates)

    def photo(self, color="navy"):
        encoded = photo_fixture(color=color, size=(31, 23))
        prepared = inquiries.prepare_photos(inquiries.decode_photos([encoded]))[0]
        return encoded, prepared

    def create(self, data=None, *, mode="private", done=True):
        data = data or self.data()
        receipt = inquiries.create(data, mode=mode, client_address="synthetic-local-peer",
                                   config=configuration())
        row = next(item for item in inquiries.list_requests()["inquiries"] if item["id"] == receipt["id"])
        if done:
            row = inquiries.update_status(receipt["id"], {"status": "done", "revision": row["revision"]})["inquiry"]
        return data, row

    def erase(self, row):
        return inquiries.erase(row["id"], {"revision": row["revision"], "confirm": True})

    def db_row(self, key):
        with store.connection() as conn:
            return conn.execute("SELECT payload,payload_hash,status,revision,consent_version,consent_at "
                                "FROM auto_parts_inquiries WHERE id=%s", (key,)).fetchone()

    def inventory(self, path, **updates):
        payload = {"name": "Sintetinė sandėlio prekė", "description": "Bandymo aprašymas",
                   "photo": path, "photos": [path], "status": "available", "quick": 20, "market": 25}
        payload.update(updates)
        return payload

    def device(self):
        from test_auto_parts_notifications import browser_subscription
        configured = notifications.configuration()
        return notifications.subscribe({"public_key": configured["public_key"],
                                        "subscription": browser_subscription()[0]})

    @contextmanager
    def http(self):
        import auto_parts_api as api
        import auto_parts_auth as auth
        from auto_parts_server import Handler
        token = auth.issue_session()
        api.register_session(token)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def call(path, data=None, *, owner=True, origin=ORIGIN, method=None, raw=None):
            headers = {"Cookie": "auto_parts_session=" + token} if owner else {}
            method = method or ("POST" if data is not None or raw is not None else "GET")
            encoded = json.dumps(data) if raw is None else raw
            if method == "POST":
                headers["Content-Type"] = "application/json"
                if origin is not None:
                    headers["Origin"] = origin
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                client.request(method, path, body=encoded if method == "POST" else None, headers=headers)
                response = client.getresponse()
                body = response.read()
                if response.getheader("Content-Type", "").startswith("application/json"):
                    body = json.loads(body)
                return response.status, body, dict(response.getheaders())
            finally:
                client.close()
        try:
            yield call
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_real_http_owner_origin_confirmation_revision_and_done_gates(self):
        data, row = self.create(done=False)
        path = "/api/inquiries/" + row["id"] + "/erase"
        request = {"revision": row["revision"], "confirm": True}
        before = self.db_row(row["id"])
        with self.http() as call:
            for public in ("0", "1"):
                with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": public}):
                    self.assertEqual(call(path, request, owner=False)[0], 401)
                    self.assertEqual(call(path, owner=False)[0], 401)
            for origin in (None, "", "null", "https://other.invalid", ORIGIN + "/", ORIGIN + ".evil.invalid"):
                with self.subTest(origin=origin):
                    self.assertEqual(call(path, request, origin=origin)[0], 403)
            self.assertEqual(call(path)[0], 405)
            for invalid in ({}, {"revision": True, "confirm": True}, {"revision": 0, "confirm": True},
                            {"revision": 1, "confirm": 1}, {"revision": 1, "confirm": False},
                            {"revision": 1, "confirm": True, "name": "unexpected"}):
                self.assertEqual(call(path, invalid)[0], 400)
            self.assertEqual(call(path, raw="x" * 2049)[0], 400)
            self.assertEqual(call(path, request)[0], 409)
            self.assertEqual(call("/api/inquiries/" + str(uuid.uuid4()) + "/erase", request)[0], 404)
            self.assertEqual(self.db_row(row["id"]), before)
            row = inquiries.update_status(row["id"], {"revision": 1, "status": "done"})["inquiry"]
            self.assertEqual(call(path, request)[0], 409)
            status, erased, headers = call(path, {"revision": 2, "confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(set(erased["inquiry"]), TOMBSTONE_FIELDS)
        self.assertEqual(erased["inquiry"]["revision"], 3)
        self.assertNotIn(data["name"], json.dumps(erased))

    def test_tombstone_drops_all_customer_content_and_original_content_digest(self):
        photo, prepared = self.photo()
        data, row = self.create(self.data(photos=[photo]))
        original_digest = self.db_row(row["id"])[1]
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_inquiries SET payload=payload || %s::jsonb WHERE id=%s",
                         (json.dumps({"item_id": str(uuid.uuid4()), "item_snapshot": {"name": "PRIVATE_ITEM_SNAPSHOT"},
                                      "unexpected_legacy_contact": "PRIVATE_LEGACY_CONTACT"}), row["id"]))
        erased = self.erase(row)
        stored = self.db_row(row["id"])
        self.assertEqual(set(stored[0]), {"erased_at"})
        self.assertEqual(stored[1], "0" * 64)
        self.assertNotEqual(stored[1], original_digest)
        self.assertEqual(stored[2:5], ("done", 3, ""))
        self.assertEqual(set(erased["inquiry"]), TOMBSTONE_FIELDS)
        self.assertEqual(erased["inquiry"]["photos"], [])
        self.assertEqual(erased["erasure"], {"deleted_photos": 1, "retained_shared_photos": 0})
        self.assertIsNone(store.get_image(prepared["id"]))
        listed = inquiries.list_requests()["inquiries"]
        self.assertEqual(listed, [erased["inquiry"]])
        self.assertEqual(inquiries.list_requests(q=data["name"])["inquiries"], [])
        self.assertNotIn("PRIVATE_", json.dumps(listed))
        self.assertNotIn(prepared["id"], json.dumps(stored, default=str))

    def test_erased_id_rejects_original_changed_retries_status_changes_and_second_erasure(self):
        photo, prepared = self.photo()
        data, row = self.create(self.data(photos=[photo]))
        erased = self.erase(row)["inquiry"]
        with patch.object(inquiries, "prepare_photos", side_effect=AssertionError("erased retry cannot store photographs")):
            for replay in (data, dict(data, notes="Different synthetic retry")):
                with self.assertRaises(inquiries.InquiryErased):
                    inquiries.create(replay)
        for revision in (row["revision"], erased["revision"]):
            with self.assertRaises(inquiries.InquiryErased):
                inquiries.update_status(row["id"], {"status": "new", "revision": revision})
            with self.assertRaises(inquiries.InquiryErased):
                inquiries.erase(row["id"], {"confirm": True, "revision": revision})
        with self.http() as call:
            self.assertEqual(call("/api/website/inquiries", data)[0], 410)
            self.assertEqual(call("/api/inquiries/" + row["id"], {"status": "new", "revision": 3})[0], 410)
        self.assertEqual(self.db_row(row["id"])[3], 3)
        self.assertIsNone(store.get_image(prepared["id"]))

    def test_concurrent_erasure_commits_once_without_duplicate_actions(self):
        photo, prepared = self.photo()
        _, row = self.create(self.data(photos=[photo, photo]))
        start = threading.Barrier(2)
        def erase_once(_):
            start.wait(timeout=5)
            try:
                return self.erase(row)
            except inquiries.InquiryErased:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(erase_once, range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(next(result for result in results if result)["erasure"]["deleted_photos"], 1)
        self.assertEqual(self.db_row(row["id"])[3], 3)
        self.assertIsNone(store.get_image(prepared["id"]))

    def test_shared_inventory_galleries_valuations_and_other_inquiries_keep_bytes(self):
        for index, owner in enumerate(("legacy_photo", "gallery", "valuation", "inquiry")):
            with self.subTest(owner=owner):
                photo, prepared = self.photo(color=(20 + index * 40, 90, 150))
                _, row = self.create(self.data(photos=[photo]))
                if owner in ("legacy_photo", "gallery"):
                    payload = self.inventory(prepared["path"], status="sold", website_visible=False,
                                             sold_at="2020-01-01T00:00:00+00:00")
                    if owner == "legacy_photo":
                        payload.pop("photos")
                    else:
                        payload["photo"] = "/api/image/" + "f" * 64
                    with store.connection() as conn:
                        conn.execute("INSERT INTO auto_parts_inventory(id,payload) VALUES (%s,%s::jsonb)",
                                     (str(uuid.uuid4()), json.dumps(payload)))
                elif owner == "valuation":
                    key = str(uuid.uuid4())
                    queue.enqueue_details(key, [prepared["path"]], "Sintetinis žinomas modelis")
                    with store.connection() as conn:
                        conn.execute("UPDATE auto_parts_valuation_queue SET rejected_at=now() WHERE id=%s", (key,))
                else:
                    self.create(self.data(photos=[photo]), done=False)
                erased = self.erase(row)
                self.assertEqual(erased["erasure"], {"deleted_photos": 0, "retained_shared_photos": 1})
                self.assertEqual(store.get_image(prepared["id"]), (prepared["mime"], prepared["data"]))
                self.assertEqual(erased["inquiry"]["photos"], [])

    def test_last_inquiry_using_shared_photo_removes_bytes(self):
        photo, prepared = self.photo()
        _, first = self.create(self.data(photos=[photo]))
        _, second = self.create(self.data(photos=[photo]))
        self.assertEqual(self.erase(first)["erasure"]["retained_shared_photos"], 1)
        self.assertTrue(store.image_exists(prepared["id"]))
        self.assertEqual(self.erase(second)["erasure"]["deleted_photos"], 1)
        self.assertFalse(store.image_exists(prepared["id"]))

    def test_new_reference_lock_wins_and_eraser_observes_committed_reference(self):
        # All three real reference writers must hold their image lock until the
        # same transaction has made the reference visible to the eraser.
        for index, kind in enumerate(("inventory", "valuation", "inquiry")):
            with self.subTest(kind=kind):
                photo, prepared = self.photo(color=(40 + index * 60, 120, 10))
                _, row = self.create(self.data(photos=[photo]))
                linked, release, erasing = threading.Event(), threading.Event(), threading.Event()
                real_lock, real_erase = store.lock_image_references, inquiries._erase_attachments
                def pause_writer(conn, paths):
                    real_lock(conn, paths)
                    linked.set()
                    if not release.wait(5):
                        raise RuntimeError("Synthetic writer release timed out")
                def observe_erase(*args):
                    erasing.set()
                    return real_erase(*args)
                def write():
                    if kind == "inventory":
                        return store.insert_item(self.inventory(prepared["path"]))
                    if kind == "valuation":
                        return queue.enqueue_details(str(uuid.uuid4()), [prepared["path"]], "Sintetinis modelis")
                    return inquiries.create(self.data(photos=[photo]))
                with patch.object(store, "lock_image_references", side_effect=pause_writer), \
                     patch.object(inquiries, "_erase_attachments", side_effect=observe_erase), \
                     ThreadPoolExecutor(max_workers=2) as pool:
                    writer = pool.submit(write)
                    try:
                        self.assertTrue(linked.wait(5))
                        eraser = pool.submit(self.erase, row)
                        self.assertTrue(erasing.wait(5))
                        self.assertFalse(eraser.done())
                    finally:
                        release.set()
                    writer.result(timeout=10)
                    erased = eraser.result(timeout=10)
                self.assertEqual(erased["erasure"], {"deleted_photos": 0, "retained_shared_photos": 1})
                self.assertTrue(store.image_exists(prepared["id"]))

    def test_erasure_lock_wins_and_stale_inventory_or_valuation_link_is_rejected(self):
        for index, kind in enumerate(("inventory", "valuation")):
            with self.subTest(kind=kind):
                photo, prepared = self.photo(color=(80 + index * 80, 40, 150))
                _, row = self.create(self.data(photos=[photo]))
                deleted, release, linking = threading.Event(), threading.Event(), threading.Event()
                real_erase, real_lock = inquiries._erase_attachments, store.lock_image_references
                def pause_erasure(*args):
                    result = real_erase(*args)
                    deleted.set()
                    if not release.wait(5):
                        raise RuntimeError("Synthetic erasure release timed out")
                    return result
                def observe_link(*args):
                    linking.set()
                    return real_lock(*args)
                with patch.object(inquiries, "_erase_attachments", side_effect=pause_erasure), \
                     patch.object(store, "lock_image_references", side_effect=observe_link), \
                     ThreadPoolExecutor(max_workers=2) as pool:
                    eraser = pool.submit(self.erase, row)
                    try:
                        self.assertTrue(deleted.wait(5))
                        if kind == "inventory":
                            writer = pool.submit(store.insert_item, self.inventory(prepared["path"]))
                        else:
                            writer = pool.submit(queue.enqueue_details, str(uuid.uuid4()), [prepared["path"]], "Sintetinis modelis")
                        self.assertTrue(linking.wait(5))
                        self.assertFalse(writer.done())
                    finally:
                        release.set()
                    self.assertEqual(eraser.result(timeout=10)["erasure"]["deleted_photos"], 1)
                    with self.assertRaises(ValueError):
                        writer.result(timeout=10)
                self.assertFalse(store.image_exists(prepared["id"]))
                with store.connection() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inventory").fetchone()[0], 0)
                    self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_valuation_queue").fetchone()[0], 0)

    def test_failure_after_image_deletion_rolls_back_everything(self):
        photo, prepared = self.photo()
        _, row = self.create(self.data(photos=[photo]))
        before = self.db_row(row["id"])
        preview = delivery.photo_response(prepared["id"], "w=480", authorized=True)
        real_erase = inquiries._erase_attachments
        def fail_after_delete(*args):
            real_erase(*args)
            raise RuntimeError("Synthetic transaction failure")
        with patch.object(inquiries, "_erase_attachments", side_effect=fail_after_delete), self.assertRaises(RuntimeError):
            self.erase(row)
        self.assertEqual(self.db_row(row["id"]), before)
        self.assertEqual(store.get_image(prepared["id"]), (prepared["mime"], prepared["data"]))
        self.assertEqual(delivery.photo_response(prepared["id"], "w=480", authorized=True), preview)

    def test_inflight_old_form_cannot_restore_erased_id_but_new_submission_keeps_its_photos(self):
        photo, prepared = self.photo()
        data, row = self.create(self.data(photos=[photo]))
        fresh = dict(data, request_id=str(uuid.uuid4()))
        deleted, release, preparing = threading.Event(), threading.Event(), threading.Event()
        real_erase, real_prepare = inquiries._erase_attachments, inquiries.prepare_photos
        def pause_erasure(*args):
            result = real_erase(*args)
            deleted.set()
            if not release.wait(5):
                raise RuntimeError("Synthetic erasure release timed out")
            return result
        def observe_prepare(*args):
            result = real_prepare(*args)
            preparing.set()
            return result
        with patch.object(inquiries, "_erase_attachments", side_effect=pause_erasure), \
             patch.object(inquiries, "prepare_photos", side_effect=observe_prepare), \
             ThreadPoolExecutor(max_workers=3) as pool:
            eraser = pool.submit(self.erase, row)
            try:
                self.assertTrue(deleted.wait(5))
                retry = pool.submit(inquiries.create, data)
                new_submission = pool.submit(inquiries.create, fresh)
                self.assertTrue(preparing.wait(5))
                self.assertFalse(retry.done())
            finally:
                release.set()
            self.assertEqual(eraser.result(timeout=10)["erasure"]["deleted_photos"], 1)
            with self.assertRaises(inquiries.InquiryErased):
                retry.result(timeout=10)
            self.assertEqual(new_submission.result(timeout=10)["id"], fresh["request_id"])
        self.assertEqual(set(self.db_row(row["id"])[0]), {"erased_at"})
        self.assertEqual(self.db_row(fresh["request_id"])[0]["photo_paths"], [prepared["path"]])
        self.assertTrue(store.image_exists(prepared["id"]))

    def test_deleted_original_and_warm_preview_are_unavailable_even_in_another_cache(self):
        photo, prepared = self.photo()
        _, row = self.create(self.data(photos=[photo]))
        with self.http() as call:
            path = prepared["path"]
            self.assertEqual(call(path, owner=False)[0], 404)
            self.assertEqual(call(path)[0], 200)
            status, preview, _ = call(path + "?w=480")
            self.assertEqual(status, 200)
            other_cache = delivery.DerivativeCache()
            other_cache.put(("photo", prepared["id"], 480), ("image/webp", preview))
            self.erase(row)
            self.assertEqual(delivery._CACHE.bytes, 0)
            self.assertEqual(call(path)[0], 404)
            with patch.object(delivery, "_CACHE", other_cache):
                self.assertEqual(call(path + "?w=480")[0], 404)
                self.assertEqual(other_cache.bytes, 0)

    def test_public_submission_does_not_deadlock_erasure_while_contact_throttle_is_locked(self):
        # Public creation reserves peer/contact limits before inserting photos.
        # Erasure must not wait for those locks while holding the image row.
        photo, prepared = self.photo()
        data, row = self.create(self.data(photos=[photo]), mode="public")
        fresh = dict(data, request_id=str(uuid.uuid4()))
        deleted, release, preparing = threading.Event(), threading.Event(), threading.Event()
        real_erase, real_prepare = inquiries._erase_attachments, inquiries.prepare_photos
        def pause_erasure(*args):
            result = real_erase(*args)
            deleted.set()
            if not release.wait(5):
                raise RuntimeError("Synthetic erasure release timed out")
            return result
        def observe_prepare(*args):
            result = real_prepare(*args)
            preparing.set()
            return result
        with patch.object(inquiries, "_erase_attachments", side_effect=pause_erasure), \
             patch.object(inquiries, "prepare_photos", side_effect=observe_prepare), \
             ThreadPoolExecutor(max_workers=2) as pool:
            eraser = pool.submit(self.erase, row)
            try:
                self.assertTrue(deleted.wait(5))
                new_submission = pool.submit(inquiries.create, fresh, mode="public",
                                             client_address="synthetic-local-peer", config=configuration())
                self.assertTrue(preparing.wait(5))
            finally:
                release.set()
            self.assertEqual(eraser.result(timeout=10)["erasure"]["deleted_photos"], 1)
            self.assertEqual(new_submission.result(timeout=10)["id"], fresh["request_id"])
        self.assertEqual(set(self.db_row(row["id"])[0]), {"erased_at"})
        self.assertEqual(self.db_row(fresh["request_id"])[0]["photo_paths"], [prepared["path"]])
        self.assertTrue(store.image_exists(prepared["id"]))

    def test_public_erasure_clears_contact_throttles_and_pending_notifications_only(self):
        device = self.device()
        data, row = self.create(mode="public")
        unrelated = str(uuid.uuid4())
        with store.connection() as conn:
            notifications.enqueue_inquiry(conn, unrelated)
            before = conn.execute("SELECT fingerprint FROM auto_parts_inquiry_throttle").fetchall()
            self.assertEqual(len(before), 3)
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), self.http() as call:
            path = "/api/inquiries/" + row["id"] + "/erase"
            self.assertEqual(call(path, {"revision": 2, "confirm": True}, owner=False)[0], 401)
            self.assertEqual(call(path, {"revision": 2, "confirm": True})[0], 200)
            self.assertEqual(call("/api/website/inquiries", data, owner=False)[0], 410)
            self.assertEqual(call("/api/inquiries", owner=False)[0], 401)
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT event_id FROM auto_parts_push_outbox").fetchall(), [(uuid.UUID(unrelated),)])
            self.assertTrue(conn.execute("SELECT enabled FROM auto_parts_push_devices WHERE id=%s", (device["id"],)).fetchone()[0])
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inquiry_throttle").fetchone()[0], 1)

    def test_already_inflight_generic_push_cannot_restore_deleted_outbox_or_retry(self):
        self.device()
        _, row = self.create(mode="public")
        sending, release = threading.Event(), threading.Event()
        observed = []
        def sender(subscription, private_key, kind, event):
            observed.append((kind, str(event)))
            sending.set()
            if not release.wait(5):
                raise RuntimeError("Synthetic sender release timed out")
            raise TimeoutError("Synthetic failed transport")
        with self.assertLogs(level="WARNING"), ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(notifications.process_one, sender)
            try:
                self.assertTrue(sending.wait(5))
                self.erase(row)
            finally:
                release.set()
            self.assertTrue(worker.result(timeout=10))
        self.assertEqual(observed, [("inquiry", row["id"])])
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_push_outbox").fetchone()[0], 0)
        self.assertFalse(notifications.process_one(lambda *args: self.fail("Erased inquiry was retried")))

    def test_erasure_does_not_change_linked_stock_sale_or_financial_audit(self):
        photo, prepared = self.photo()
        inquiries.create(self.data(photos=[photo]))
        inventory_id = store.insert_item(self.inventory(prepared["path"], purchase_cost_cents=500,
                                                        purchased_on="2026-01-01", kind="part"))
        data, row = self.create(self.data(service="parts", item_id=inventory_id))
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_inventory SET payload=payload || %s::jsonb WHERE id=%s",
                         (json.dumps({"status": "sold", "sold_at": "2026-12-01T12:00:00+00:00", "actual_price_cents": 1900}), inventory_id))
            before_stock = conn.execute("SELECT * FROM auto_parts_inventory").fetchall()
            before_audit = conn.execute("SELECT * FROM auto_parts_cost_audit").fetchall()
        self.assertEqual(row["item_id"], inventory_id)
        self.assertIn("item_snapshot", row)
        erased = self.erase(row)
        self.assertNotIn("item_id", erased["inquiry"])
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT * FROM auto_parts_inventory").fetchall(), before_stock)
            self.assertEqual(conn.execute("SELECT * FROM auto_parts_cost_audit").fetchall(), before_audit)
        self.assertTrue(store.image_exists(prepared["id"]))


if __name__ == "__main__":
    unittest.main()
