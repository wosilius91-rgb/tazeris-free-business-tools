"""Owner push contracts with real cryptography and disposable local PostgreSQL.

No external notification is sent. Only the HTTP transport is replaced for the
pywebpush contract; the actual encryption, VAPID signing and requests path run.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import http.client
import http.server
import json
import os
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import http_ece
from py_vapid import Vapid
from pywebpush import WebPushException
import requests

import auto_parts_inquiries as inquiries
import auto_parts_notifications as notifications
import auto_parts_storage as store


ORIGIN = "https://autovalta.example.lt"
SECRET = "synthetic-notification-test-secret-0123456789"


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def browser_subscription(endpoint=None):
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    endpoint = endpoint or "https://fcm.googleapis.com/fcm/send/synthetic-" + uuid.uuid4().hex
    return {"endpoint": endpoint, "expirationTime": None, "keys": {"p256dh": b64(public), "auth": b64(auth)}}, private, auth


def response(status):
    result = requests.Response()
    result.status_code, result._content = status, b"PRIVATE_PROVIDER_MESSAGE"
    result.reason = "Synthetic response"
    return result


def inquiry_data():
    return {"request_id": str(uuid.uuid4()), "service": "buy", "name": "Sintetinis klientas",
            "phone": "+37061234567", "email": "", "vehicle": "TESTINIS automobilis",
            "place": "Izoliuotas testas", "notes": "PRIVATE_CUSTOMER_NOTE", "consent": True}


class PushLibraryContractTests(unittest.TestCase):
    def test_browser_endpoint_and_real_ec_key_validation(self):
        info, _, _ = browser_subscription()
        for endpoint in (info["endpoint"], "https://updates.push.services.mozilla.com/wpush/v2/synthetic",
                         "https://web.push.apple.com/synthetic-subscription"):
            with self.subTest(endpoint=endpoint):
                candidate = {**info, "endpoint": endpoint}
                self.assertEqual(notifications.subscription(candidate)["endpoint"], endpoint)
                self.assertNotIn("expirationTime", notifications.subscription(candidate))
        for endpoint in ("http://fcm.googleapis.com/fcm/send/synthetic", "https://127.0.0.1/synthetic-subscription",
                         "https://fcm.googleapis.com.evil.invalid/fcm/send/synthetic",
                         "https://x@fcm.googleapis.com/fcm/send/synthetic",
                         "https://fcm.googleapis.com:443/fcm/send/synthetic",
                         "https://fcm.googleapis.com/fcm/send/synthetic?target=other",
                         "https://fcm.googleapis.com/fcm/send/synthetic#secret", info["endpoint"] + "\n"):
            with self.subTest(endpoint=endpoint), self.assertRaises(notifications.NotificationError):
                notifications.subscription({**info, "endpoint": endpoint})
        for keys in ({"p256dh": b64(b"\x04" + b"\x00" * 64), "auth": info["keys"]["auth"]},
                     {"p256dh": info["keys"]["p256dh"], "auth": b64(b"short")},
                     {"p256dh": info["keys"]["p256dh"], "auth": info["keys"]["auth"], "private": "unexpected"}):
            with self.subTest(keys=list(keys)), self.assertRaises(notifications.NotificationError):
                notifications.subscription({**info, "keys": keys})

    def test_actual_webpush_encryption_vapid_and_bounded_no_redirect_transport(self):
        info, browser_private, auth_secret = browser_subscription()
        vapid_private = ec.generate_private_key(ec.SECP256R1())
        event = str(uuid.uuid4())
        calls = []
        def transport(session, request, **kwargs):
            calls.append((session.trust_env, request, kwargs))
            return response(201)
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), patch.object(requests.Session, "send", transport):
            result = notifications._send(info, vapid_private, "inquiry", event)
        self.assertEqual(result.status_code, 201)
        self.assertEqual(len(calls), 1)
        trust_env, request, options = calls[0]
        self.assertFalse(trust_env)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url, info["endpoint"])
        self.assertEqual(options["timeout"], 8)
        self.assertIs(options["allow_redirects"], False)
        self.assertEqual(options["proxies"], {})
        self.assertEqual(request.headers["Content-Encoding"], "aes128gcm")
        self.assertEqual(str(request.headers["TTL"]), "86400")
        self.assertEqual(request.headers["Urgency"], "normal")
        self.assertTrue(Vapid.verify(request.headers["Authorization"]))
        tokens = dict(part.split("=", 1) for part in request.headers["Authorization"].split(" ", 1)[1].split(","))
        claim_segment = tokens["t"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(claim_segment + "=" * (-len(claim_segment) % 4)))
        self.assertEqual(claims["aud"], "https://fcm.googleapis.com")
        self.assertEqual(claims["sub"], ORIGIN)
        self.assertGreater(claims["exp"], time.time())
        self.assertLessEqual(claims["exp"], time.time() + 86400)
        decoded = http_ece.decrypt(request.body, private_key=browser_private, auth_secret=auth_secret, version="aes128gcm")
        payload = json.loads(decoded)
        self.assertEqual(set(payload), {"title", "body", "tag", "url"})
        self.assertEqual(payload["title"], "AUTOVALTA")
        self.assertEqual(payload["url"], "/valdymas?skiltis=klientai")
        self.assertEqual(payload["tag"], "autovalta-inquiry-" + event)
        self.assertNotIn(info["endpoint"].encode(), decoded)
        self.assertNotIn(b"PRIVATE_", decoded)
        self.assertNotIn(payload["body"].encode(), request.body)

    def test_radar_test_notification_is_explicitly_a_test_and_opens_private_radar(self):
        info, browser_private, auth_secret = browser_subscription()
        calls = []
        def transport(session, request, **kwargs):
            calls.append(request)
            return response(201)
        event = str(uuid.uuid4())
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), patch.object(requests.Session, "send", transport):
            notifications._send(info, ec.generate_private_key(ec.SECP256R1()), "test", event)
        self.assertEqual(len(calls), 1)
        payload = json.loads(http_ece.decrypt(calls[0].body, private_key=browser_private, auth_secret=auth_secret, version="aes128gcm"))
        self.assertEqual(payload["url"], "/valdymas?skiltis=radaras")
        self.assertEqual(payload["tag"], "autovalta-test-" + event)
        self.assertIn("BANDOMASIS", payload["body"])
        self.assertIn("Tai nėra naujas skelbimas", payload["body"])

    def test_actual_library_propagates_redirect_and_timeout_without_second_request(self):
        info, _, _ = browser_subscription()
        private = ec.generate_private_key(ec.SECP256R1())
        calls = []
        def redirect(session, request, **kwargs):
            calls.append((request.url, kwargs))
            result = response(302)
            result.headers["Location"] = "http://127.0.0.1/private"
            return result
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), patch.object(requests.Session, "send", redirect):
            with self.assertRaises(WebPushException) as caught:
                notifications._send(info, private, "test", uuid.uuid4())
        self.assertEqual(caught.exception.response.status_code, 302)
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0][1]["allow_redirects"])
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN}), patch.object(requests.Session, "send", side_effect=requests.Timeout("PRIVATE_TIMEOUT")) as send:
            with self.assertRaises(requests.Timeout):
                notifications._send(info, private, "test", uuid.uuid4())
        self.assertEqual(send.call_count, 1)


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class PushPostgresTests(unittest.TestCase):
    def setUp(self):
        from psycopg import sql
        self.url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(self.url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
            raise RuntimeError("Refusing non-local test database")
        self.base = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url,
            "AUTO_PARTS_SESSION_SECRET": SECRET, "AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN,
            "AUTO_PARTS_WEBSITE_PUBLIC": "0"})
        self.base.start()
        self.schema = "push_fixture_" + uuid.uuid4().hex
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.scope = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url + ("&" if "?" in self.url else "?") + "options=-csearch_path%3D" + self.schema})
        self.scope.start()
        store.initialize()
        with store.connection() as conn:
            notifications.initialize(conn)
            inquiries.initialize(conn)

    def tearDown(self):
        from psycopg import sql
        self.scope.stop()
        try:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.base.stop()

    def device(self, info=None):
        info = info or browser_subscription()[0]
        configured = notifications.configuration()
        return notifications.subscribe({"public_key": configured["public_key"], "subscription": info}), info

    def enqueue(self, key=None):
        key = key or str(uuid.uuid4())
        with store.connection() as conn:
            notifications.enqueue_inquiry(conn, key)
        return key

    def jobs(self):
        with store.connection() as conn:
            rows = conn.execute("SELECT device_id,event_id,kind,status,attempts,last_error,lease_token,sent_at "
                                "FROM auto_parts_push_outbox ORDER BY created_at,event_id").fetchall()
        fields = ("device", "event", "kind", "status", "attempts", "error", "lease", "sent_at")
        return [dict(zip(fields, row)) for row in rows]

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
        def call(path, data=None, *, authorized=True, origin=ORIGIN, method=None, raw=None):
            headers = {"Cookie": "auto_parts_session=" + token} if authorized else {}
            method = method or ("POST" if data is not None or raw is not None else "GET")
            encoded = json.dumps(data) if raw is None else raw
            if method == "POST":
                headers.update({"Content-Type": "application/json", "Origin": origin})
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                client.request(method, path, body=encoded if method == "POST" else None, headers=headers)
                reply = client.getresponse()
                return reply.status, json.loads(reply.read())
            finally:
                client.close()
        try:
            yield call
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_real_http_authentication_csrf_validation_and_subscription_lifecycle(self):
        info, _, _ = browser_subscription()
        with self.http() as call:
            self.assertEqual(call("/api/notifications/config", authorized=False)[0], 401)
            self.assertEqual(call("/api/notifications/subscribe", {}, authorized=False)[0], 401)
            self.assertEqual(call("/api/notifications/subscribe", {}, origin="https://foreign.invalid")[0], 403)
            self.assertEqual(call("/api/notifications/subscribe")[0], 405)
            status, configured = call("/api/notifications/config")
            self.assertEqual(status, 200)
            self.assertEqual(configured["active_devices"], 0)
            self.assertEqual(call("/api/notifications/config", {})[0], 405)
            self.assertEqual(call("/api/notifications/subscribe", raw="x" * 4097)[0], 400)
            self.assertEqual(call("/api/notifications/subscribe", {"public_key": "wrong", "subscription": info})[0], 400)
            status, device = call("/api/notifications/subscribe", {"public_key": configured["public_key"], "subscription": info})
            self.assertEqual(status, 200)
            self.assertTrue(device["enabled"])
            status, state = call("/api/notifications/device", {"endpoint": info["endpoint"]})
            self.assertEqual(status, 200)
            self.assertEqual(state["id"], device["id"])
            self.assertEqual(call("/api/notifications/test", {"id": device["id"]})[0], 200)
            self.assertEqual(call("/api/notifications/test", {"id": device["id"]})[0], 429)
            for result in (device, state, configured):
                self.assertNotIn(info["endpoint"], json.dumps(result))
                self.assertNotIn(info["keys"]["auth"], json.dumps(result))
            self.assertEqual(call("/api/notifications/unsubscribe", {"id": device["id"]})[0], 200)
            self.assertFalse(call("/api/notifications/device", {"endpoint": info["endpoint"]})[1]["enabled"])
            self.assertEqual(notifications.configuration()["active_devices"], 0)
            self.assertEqual(self.jobs(), [])

    def test_subscription_and_vapid_private_key_are_encrypted_and_reused(self):
        device, info = self.device()
        first = notifications.configuration()
        second, _ = self.device(info)
        self.assertEqual(second["id"], device["id"])
        self.assertEqual(notifications.configuration()["public_key"], first["public_key"])
        with store.connection() as conn:
            public, sealed = conn.execute("SELECT public_key,encrypted_private FROM auto_parts_push_config").fetchone()
            digest, subscription = conn.execute("SELECT endpoint_hash,encrypted_subscription FROM auto_parts_push_devices").fetchone()
        raw_key = notifications._open(sealed, b"key")
        key = serialization.load_der_private_key(raw_key, None)
        self.assertEqual(public, b64(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)))
        self.assertNotIn(raw_key, bytes(sealed))
        self.assertNotIn(info["endpoint"].encode(), bytes(subscription))
        self.assertNotIn(info["keys"]["auth"].encode(), bytes(subscription))
        self.assertEqual(digest, hashlib.sha256(info["endpoint"].encode()).hexdigest())
        self.assertEqual(json.loads(notifications._open(subscription, digest.encode())), notifications.subscription(info))
        with patch.dict(os.environ, {"AUTO_PARTS_SESSION_SECRET": "different-synthetic-secret-0123456789"}):
            with self.assertRaises(notifications.NotificationError):
                notifications.configuration()

    def test_concurrent_device_limit_and_renewal_are_atomic(self):
        key = notifications.configuration()["public_key"]
        infos = [browser_subscription()[0] for _ in range(7)]
        def subscribe(info):
            try:
                return notifications.subscribe({"public_key": key, "subscription": info})
            except notifications.NotificationLimit:
                return None
        with ThreadPoolExecutor(max_workers=7) as pool:
            results = list(pool.map(subscribe, infos))
        self.assertEqual(sum(value is not None for value in results), notifications.MAX_DEVICES)
        self.assertEqual(notifications.configuration()["active_devices"], notifications.MAX_DEVICES)
        index = next(i for i, value in enumerate(results) if value)
        self.assertEqual(subscribe(infos[index])["id"], results[index]["id"])
        notifications.unsubscribe({"id": results[index]["id"]})
        self.assertIsNotNone(subscribe(infos[next(i for i, value in enumerate(results) if value is None)]))

    def test_enabled_device_from_old_origin_cannot_bypass_current_limit(self):
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": "https://old-autovalta.example.lt"}):
            _, old_info = self.device()
        for _ in range(notifications.MAX_DEVICES):
            self.device()
        with self.assertRaises(notifications.NotificationLimit):
            self.device(old_info)
        self.assertEqual(notifications.configuration()["active_devices"], notifications.MAX_DEVICES)

    def test_public_inquiry_retry_enqueues_once_and_private_inquiry_never_enqueues(self):
        self.device()
        data = inquiry_data()
        config = {"services": {"buy": True, "parts": True, "transport": False}}
        def create(_):
            return inquiries.create(data, mode="public", client_address="synthetic", config=config)
        with ThreadPoolExecutor(max_workers=3) as pool:
            receipts = list(pool.map(create, range(3)))
        self.assertEqual(sum(not receipt["duplicate"] for receipt in receipts), 1)
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(str(self.jobs()[0]["event"]), data["request_id"])
        inquiries.create(inquiry_data(), mode="private")
        self.assertEqual(len(self.jobs()), 1)

    def test_inquiry_and_outbox_roll_back_together_on_enqueue_failure(self):
        self.device()
        data = inquiry_data()
        enqueue = notifications.enqueue_inquiry
        def fail_after_enqueue(conn, key):
            enqueue(conn, key)
            raise RuntimeError("synthetic transaction abort")
        with patch.object(notifications, "enqueue_inquiry", side_effect=fail_after_enqueue):
            with self.assertRaises(RuntimeError):
                inquiries.create(data, mode="public", client_address="synthetic", config={"services": {"buy": True}})
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_inquiries WHERE id=%s", (data["request_id"],)).fetchone()[0], 0)
        self.assertEqual(self.jobs(), [])

    def test_actual_public_inquiry_http_dispatch_atomically_queues_notification(self):
        import auto_parts_website as website
        self.device()
        settings = {"name": "AUTOVALTA", "phone": "+37061234567", "email": "",
                    "operator_name": "Testinis vykdytojas", "territory": "Testinė teritorija",
                    "transport_details": "", "services": {"buy": True, "transport": False, "parts": True}}
        with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": "1"}), patch.object(website.settings, "read", return_value=settings), self.http() as call:
            data = inquiry_data()
            status, receipt = call("/api/website/inquiries", data, authorized=False)
            self.assertEqual(status, 201)
            self.assertEqual(call("/api/website/inquiries", data, authorized=False)[0], 200)
            self.assertEqual(str(self.jobs()[0]["event"]), receipt["id"])
            self.assertEqual(len(self.jobs()), 1)
            self.assertEqual(call("/api/notifications/config", authorized=False)[0], 401)

    def test_concurrent_workers_deliver_one_lease_and_mark_success(self):
        self.device()
        self.enqueue()
        entered, release, calls = threading.Event(), threading.Event(), []
        def sender(*args):
            calls.append(args)
            entered.set()
            self.assertTrue(release.wait(5))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(notifications.process_one, sender)
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(pool.submit(notifications.process_one, sender).result(5))
            finally:
                release.set()
            self.assertTrue(first.result(5))
        self.assertEqual(len(calls), 1)
        job = self.jobs()[0]
        self.assertEqual((job["status"], job["attempts"], job["error"], job["lease"]), ("sent", 1, None, None))
        self.assertIsNotNone(job["sent_at"])
        self.assertIsNotNone(notifications.configuration()["last_sent_at"])

    def test_temporary_failure_retries_without_logging_provider_or_customer_data(self):
        self.device()
        self.enqueue()
        def unavailable(*args):
            raise WebPushException("PRIVATE_ERROR_AND_ENDPOINT", response=response(503))
        with self.assertLogs(level="WARNING") as logs:
            self.assertTrue(notifications.process_one(unavailable))
        self.assertNotIn("PRIVATE_", str(logs.output))
        self.assertEqual((self.jobs()[0]["status"], self.jobs()[0]["attempts"], self.jobs()[0]["error"]), ("queued", 1, "temporary"))
        self.assertFalse(notifications.process_one(lambda *args: None))
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_push_outbox SET next_attempt_at=now()-interval '1 second'")
        self.assertTrue(notifications.process_one(lambda *args: None))
        self.assertEqual((self.jobs()[0]["status"], self.jobs()[0]["attempts"]), ("sent", 2))

    def test_gone_device_is_disabled_and_queued_notifications_cancelled(self):
        device, info = self.device()
        self.enqueue()
        self.enqueue()
        def gone(*args):
            raise WebPushException("PRIVATE_GONE_ENDPOINT", response=response(410))
        with self.assertLogs(level="WARNING"):
            self.assertTrue(notifications.process_one(gone))
        self.assertEqual(sorted(job["status"] for job in self.jobs()), ["cancelled", "failed"])
        self.assertFalse(notifications.device_state({"endpoint": info["endpoint"]})["enabled"])
        self.assertFalse(notifications.process_one(lambda *args: self.fail("Disabled device delivered")))
        self.assertEqual(notifications.configuration()["active_devices"], 0)

    def test_concurrent_test_notification_throttle_allows_one_per_minute(self):
        device, _ = self.device()
        def request(_):
            try:
                notifications.test_notification({"id": device["id"]})
                return True
            except notifications.NotificationLimit:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(request, range(4))), 1)
        self.assertEqual(len(self.jobs()), 1)
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_push_outbox SET created_at=now()-interval '61 seconds'")
        self.assertTrue(request(0))
        self.assertEqual(len(self.jobs()), 2)

    def test_private_latest_radar_test_state_distinguishes_queue_from_provider_acceptance(self):
        device, info = self.device()
        other, other_info = self.device()
        lookup = {"endpoint": info["endpoint"]}
        self.assertIsNone(notifications.device_state(lookup)["latest_test"])
        notifications.test_notification({"id": device["id"]})
        queued = notifications.device_state(lookup)["latest_test"]
        self.assertEqual((queued["status"], queued["attempts"], queued["sent_at"]), ("queued", 0, None))
        self.assertIsNone(notifications.device_state({"endpoint": other_info["endpoint"]})["latest_test"])
        self.assertTrue(notifications.process_one(lambda *args: None))
        accepted = notifications.device_state(lookup)["latest_test"]
        self.assertEqual((accepted["status"], accepted["attempts"]), ("sent", 1))
        self.assertIsNotNone(accepted["sent_at"])
        self.assertEqual(accepted["created_at"], queued["created_at"])
        self.assertNotIn(info["endpoint"], json.dumps(accepted))
        self.assertNotIn(info["keys"]["auth"], json.dumps(accepted))
        notifications.test_notification({"id": other["id"]})
        def gone(*args):
            raise WebPushException("synthetic expired device", response=response(410))
        with self.assertLogs(level="WARNING"):
            self.assertTrue(notifications.process_one(gone))
        failed = notifications.device_state({"endpoint": other_info["endpoint"]})["latest_test"]
        self.assertEqual((failed["status"], failed["attempts"], failed["sent_at"]), ("failed", 1, None))
        self.assertEqual(notifications.device_state(lookup)["latest_test"], accepted)

    def test_expired_exhausted_lease_and_old_event_are_terminal(self):
        self.device()
        exhausted = self.enqueue()
        old = self.enqueue()
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_push_outbox SET status='processing',attempts=%s,lease_until=now()-interval '1 second',lease_token=%s WHERE event_id=%s",
                         (notifications.MAX_ATTEMPTS, str(uuid.uuid4()), exhausted))
            conn.execute("UPDATE auto_parts_push_outbox SET created_at=now()-interval '25 hours' WHERE event_id=%s", (old,))
        self.assertFalse(notifications.process_one(lambda *args: self.fail("Expired event delivered")))
        jobs = {str(job["event"]): job for job in self.jobs()}
        self.assertEqual(jobs[exhausted]["status"], "failed")
        self.assertIsNone(jobs[exhausted]["lease"])
        self.assertEqual(jobs[old]["error"], "expired")


if __name__ == "__main__":
    unittest.main()
