"""Opt-in owner Web Push with an encrypted subscription store and durable outbox.

Only a signed-in owner can enroll a device. Customer inquiries enqueue a generic
notification; names, contacts, messages and photographs never enter push payloads.
No email/SMS service, paid account, or public notification subscription is used.
"""
import base64
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import auto_parts_storage as store

MAX_DEVICES = 5
MAX_ATTEMPTS = 5
_WAKE = threading.Event()
_AAD = b"AUTOVALTA owner notifications v1"


class NotificationError(ValueError):
    pass


class NotificationLimit(NotificationError):
    pass


def initialize(conn):
    def exists():
        return conn.execute("SELECT to_regclass('auto_parts_push_config'), "
                            "to_regclass('auto_parts_push_devices'), "
                            "to_regclass('auto_parts_push_outbox')").fetchone()
    if all(exists()):
        return
    conn.execute("SELECT pg_advisory_xact_lock(754320109209)")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_push_config (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        public_key text NOT NULL, encrypted_private bytea NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_push_devices (
        id uuid PRIMARY KEY, endpoint_hash text NOT NULL UNIQUE,
        encrypted_subscription bytea NOT NULL, origin text NOT NULL,
        enabled boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        last_success_at timestamptz, last_error text)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_push_outbox (
        device_id uuid NOT NULL REFERENCES auto_parts_push_devices(id) ON DELETE CASCADE,
        event_id uuid NOT NULL, kind text NOT NULL CHECK(kind IN ('inquiry','test')),
        status text NOT NULL DEFAULT 'queued'
            CHECK(status IN ('queued','processing','sent','failed','cancelled')),
        attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
        next_attempt_at timestamptz NOT NULL DEFAULT now(),
        lease_until timestamptz, lease_token uuid, last_error text,
        created_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz,
        PRIMARY KEY(device_id,event_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS auto_parts_push_outbox_due "
                 "ON auto_parts_push_outbox(next_attempt_at) WHERE status IN ('queued','processing')")


def _cipher():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from auto_parts_auth import _secret
    return AESGCM(hashlib.sha256(_AAD + b"\0" + _secret()).digest())


def _seal(value, purpose):
    nonce = os.urandom(12)
    return nonce + _cipher().encrypt(nonce, value, _AAD + purpose)


def _open(value, purpose):
    from cryptography.exceptions import InvalidTag
    try:
        value = bytes(value)
        return _cipher().decrypt(value[:12], value[12:], _AAD + purpose)
    except (InvalidTag, ValueError):
        raise NotificationError("Nepavyko perskaityti pranešimų prijungimo. Kreipkitės dėl svetainės nustatymų atkūrimo.") from None


def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value, length):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value) or len(value) > 160:
        raise NotificationError("Netinkami šio įrenginio pranešimų duomenys.")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise NotificationError("Netinkami šio įrenginio pranešimų duomenys.") from None
    if len(raw) != length:
        raise NotificationError("Netinkami šio įrenginio pranešimų duomenys.")
    return raw


def _endpoint(value):
    if not isinstance(value, str) or not 30 <= len(value) <= 2048 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise NotificationError("Netinkamas pranešimų paslaugos adresas.")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        # A browser-provided endpoint is not an arbitrary outbound URL. Keep the
        # allowlist narrow and never follow a provider redirect to another host.
        known = host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
        if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port is not None
                or parsed.query or parsed.fragment or not known or not parsed.path.startswith("/")
                or len(parsed.path) < 8 or "\\" in value):
            raise ValueError()
    except ValueError:
        raise NotificationError("Šios naršyklės pranešimų paslauga nepalaikoma. Telefone atverkite svetainę per Chrome.") from None
    return value


def subscription(value):
    from cryptography.hazmat.primitives.asymmetric import ec
    if not isinstance(value, dict) or set(value) - {"endpoint", "expirationTime", "keys"}:
        raise NotificationError("Netinkami šio įrenginio pranešimų duomenys.")
    keys = value.get("keys")
    if not isinstance(keys, dict) or set(keys) != {"p256dh", "auth"}:
        raise NotificationError("Netinkami šio įrenginio pranešimų duomenys.")
    public = _decode(keys["p256dh"], 65)
    auth = _decode(keys["auth"], 16)
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    except ValueError:
        raise NotificationError("Netinkamas įrenginio pranešimų raktas.") from None
    return {"endpoint": _endpoint(value.get("endpoint")), "keys": {"p256dh": _b64(public), "auth": _b64(auth)}}


def _key(conn):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    conn.execute("SELECT pg_advisory_xact_lock(754320109210)")
    row = conn.execute("SELECT public_key,encrypted_private FROM auto_parts_push_config WHERE singleton").fetchone()
    if row:
        private = serialization.load_der_private_key(_open(row[1], b"key"), password=None)
        return row[0], private
    private = ec.generate_private_key(ec.SECP256R1())
    public = _b64(private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
    raw = private.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    conn.execute("INSERT INTO auto_parts_push_config (singleton,public_key,encrypted_private) VALUES (true,%s,%s)",
                 (public, _seal(raw, b"key")))
    return public, private


def configuration():
    from auto_parts_origin import public_origin
    origin = public_origin()
    with store.connection() as conn:
        initialize(conn)
        public, _ = _key(conn)
        count, last = conn.execute("SELECT count(*),max(last_success_at) FROM auto_parts_push_devices "
                                   "WHERE enabled AND origin=%s", (origin,)).fetchone()
        pending, failed = conn.execute("""SELECT
            count(*) FILTER(WHERE o.status IN ('queued','processing')),
            count(*) FILTER(WHERE o.status='failed') FROM auto_parts_push_outbox o
            JOIN auto_parts_push_devices d ON d.id=o.device_id WHERE d.enabled AND d.origin=%s
            AND o.created_at > now()-interval '7 days'""", (origin,)).fetchone()
    return {"public_key": public, "active_devices": count, "max_devices": MAX_DEVICES,
            "pending": pending, "failed": failed, "last_sent_at": last.isoformat() if last else None}


def subscribe(data):
    from auto_parts_origin import public_origin
    if not isinstance(data, dict) or set(data) != {"subscription", "public_key"}:
        raise NotificationError("Netinkama pranešimų prijungimo užklausa.")
    info = subscription(data["subscription"])
    digest = hashlib.sha256(info["endpoint"].encode()).hexdigest()
    origin = public_origin()
    with store.connection() as conn:
        initialize(conn)
        public, _ = _key(conn)
        if data["public_key"] != public:
            raise NotificationError("Pranešimų nustatymai pasikeitė. Atnaujinkite puslapį ir bandykite dar kartą.")
        current = conn.execute("SELECT id,enabled,origin FROM auto_parts_push_devices WHERE endpoint_hash=%s", (digest,)).fetchone()
        count = conn.execute("SELECT count(*) FROM auto_parts_push_devices WHERE enabled AND origin=%s", (origin,)).fetchone()[0]
        if count >= MAX_DEVICES and not (current and current[1] and current[2] == origin):
            raise NotificationLimit("Pranešimai jau įjungti 5 įrenginiuose. Pirmiausia išjunkite nereikalingame įrenginyje.")
        row = conn.execute("""INSERT INTO auto_parts_push_devices
            (id,endpoint_hash,encrypted_subscription,origin) VALUES (%s,%s,%s,%s)
            ON CONFLICT(endpoint_hash) DO UPDATE SET encrypted_subscription=excluded.encrypted_subscription,
                origin=excluded.origin,enabled=true,updated_at=now(),last_error=NULL RETURNING id""",
            (str(uuid.uuid4()), digest, _seal(json.dumps(info).encode(), digest.encode()), origin)).fetchone()
    return {"ok": True, "id": str(row[0]), "enabled": True}


def device_state(data):
    from auto_parts_origin import public_origin
    if not isinstance(data, dict) or set(data) != {"endpoint"}:
        raise NotificationError("Netinkama įrenginio užklausa.")
    digest = hashlib.sha256(_endpoint(data["endpoint"]).encode()).hexdigest()
    with store.connection() as conn:
        initialize(conn)
        row = conn.execute("SELECT id,enabled,last_success_at,last_error FROM auto_parts_push_devices "
                           "WHERE endpoint_hash=%s AND origin=%s", (digest, public_origin())).fetchone()
        latest = conn.execute("""SELECT status,attempts,created_at,sent_at FROM auto_parts_push_outbox
            WHERE device_id=%s AND kind='test' ORDER BY created_at DESC,event_id DESC LIMIT 1""",
            (row[0],)).fetchone() if row else None
    return {"id": str(row[0]) if row else None, "enabled": bool(row and row[1]),
            "last_sent_at": row[2].isoformat() if row and row[2] else None,
            "needs_attention": bool(row and row[3]),
            "latest_test": {"status": latest[0], "attempts": latest[1],
                            "created_at": latest[2].isoformat(),
                            "sent_at": latest[3].isoformat() if latest[3] else None} if latest else None}


def _device_id(data):
    if not isinstance(data, dict) or set(data) != {"id"}:
        raise NotificationError("Netinkama įrenginio užklausa.")
    try:
        return str(uuid.UUID(data["id"]))
    except (ValueError, TypeError, AttributeError):
        raise NotificationError("Netinkama įrenginio užklausa.") from None


def unsubscribe(data):
    from auto_parts_origin import public_origin
    key = _device_id(data)
    with store.connection() as conn:
        initialize(conn)
        conn.execute("DELETE FROM auto_parts_push_devices WHERE id=%s AND origin=%s", (key, public_origin()))
    return {"ok": True}


def enqueue_inquiry(conn, inquiry_id):
    """Called in the same transaction as the customer inquiry. No network I/O."""
    from auto_parts_origin import public_origin
    initialize(conn)
    conn.execute("""INSERT INTO auto_parts_push_outbox(device_id,event_id,kind)
        SELECT id,%s,'inquiry' FROM auto_parts_push_devices WHERE enabled AND origin=%s
        ON CONFLICT DO NOTHING""", (inquiry_id, public_origin()))


def test_notification(data):
    from auto_parts_origin import public_origin
    key = _device_id(data)
    with store.connection() as conn:
        initialize(conn)
        row = conn.execute("SELECT id FROM auto_parts_push_devices WHERE id=%s AND origin=%s AND enabled FOR UPDATE",
                           (key, public_origin())).fetchone()
        if row is None:
            raise NotificationError("Pirmiausia įjunkite pranešimus šiame įrenginyje.")
        if conn.execute("SELECT 1 FROM auto_parts_push_outbox WHERE device_id=%s AND kind='test' "
                        "AND created_at > now()-interval '1 minute'", (key,)).fetchone():
            raise NotificationLimit("Bandomasis pranešimas jau paruoštas. Kitą galėsite siųsti po minutės.")
        conn.execute("INSERT INTO auto_parts_push_outbox(device_id,event_id,kind) VALUES (%s,%s,'test')",
                     (key, str(uuid.uuid4())))
    wake()
    return {"ok": True, "queued": True}


def wake():
    _WAKE.set()


def _send(info, private, kind, event_id):
    from pywebpush import webpush
    from py_vapid import Vapid
    import requests
    from auto_parts_origin import public_origin

    class NoRedirectSession(requests.Session):
        def request(self, method, url, **kwargs):
            _endpoint(url)
            kwargs["allow_redirects"] = False
            return super().request(method, url, **kwargs)

    payload = {"title": "AUTOVALTA", "body": "Gauta nauja kliento užklausa. Atverkite skiltį „Klientai“." if kind == "inquiry"
               else "BANDOMASIS radaro pranešimas. Paspauskite ir atverkite radarą. Tai nėra naujas skelbimas.",
               "tag": "autovalta-" + kind + "-" + str(event_id),
               "url": "/valdymas?skiltis=klientai" if kind == "inquiry" else "/valdymas?skiltis=radaras"}
    with NoRedirectSession() as session:
        session.trust_env = False
        return webpush(info, data=json.dumps(payload, ensure_ascii=False), vapid_private_key=Vapid(private),
                       # py-vapid validates HTTPS contact URIs as a bare origin.
                       # The site's real HTTPS origin avoids inventing an email.
                       vapid_claims={"sub": public_origin()},
                       ttl=86400, timeout=8, requests_session=session, headers={"Urgency": "normal"})


def process_one(sender=None):
    """Lease one notification; transient failures cannot roll back an inquiry."""
    from auto_parts_origin import public_origin
    sender = sender or _send
    token = str(uuid.uuid4())
    with store.connection() as conn:
        initialize(conn)
        # Expired events never arrive weeks later after a server restart.
        conn.execute("UPDATE auto_parts_push_outbox SET status='failed',last_error='expired' "
                     "WHERE status IN ('queued','processing') AND created_at<now()-interval '1 day'")
        conn.execute("UPDATE auto_parts_push_outbox SET status='failed',last_error='delivery_failed',lease_token=NULL "
                     "WHERE status='processing' AND lease_until<=now() AND attempts>=%s", (MAX_ATTEMPTS,))
        conn.execute("DELETE FROM auto_parts_push_outbox WHERE created_at<now()-interval '30 days'")
        row = conn.execute("""SELECT o.device_id,o.event_id,o.kind,o.attempts,
            d.endpoint_hash,d.encrypted_subscription FROM auto_parts_push_outbox o
            JOIN auto_parts_push_devices d ON d.id=o.device_id
            WHERE d.enabled AND d.origin=%s AND o.attempts<%s AND
            ((o.status='queued' AND o.next_attempt_at<=now()) OR
             (o.status='processing' AND o.lease_until<=now()))
            ORDER BY o.created_at FOR UPDATE OF o SKIP LOCKED LIMIT 1""",
            (public_origin(), MAX_ATTEMPTS)).fetchone()
        if not row:
            return False
        device, event, kind, attempts, digest, sealed = row
        conn.execute("""UPDATE auto_parts_push_outbox SET status='processing',attempts=attempts+1,
            lease_until=now()+interval '60 seconds',lease_token=%s WHERE device_id=%s AND event_id=%s""",
            (token, device, event))
    error, retry, gone = None, False, False
    try:
        info = subscription(json.loads(_open(sealed, digest.encode())))
        with store.connection() as conn:
            _, private = _key(conn)
            still_enabled = conn.execute("SELECT 1 FROM auto_parts_push_devices WHERE id=%s AND enabled AND origin=%s",
                                         (device, public_origin())).fetchone()
        if not still_enabled:
            return True
        sender(info, private, kind, event)
    except Exception as exc:
        # Never log a provider response, endpoint, subscription, message or key.
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if status is None:
            status = getattr(exc, "status_code", None)
        gone = status in (404, 410)
        retry = status in (408, 425, 429) or (isinstance(status, int) and status >= 500) or isinstance(exc, (TimeoutError, OSError))
        try:
            from requests.exceptions import ConnectionError, Timeout
            retry = retry or isinstance(exc, (ConnectionError, Timeout))
        except ImportError:
            pass
        error = "expired_device" if gone else "temporary" if retry else "delivery_failed"
        logging.warning("AUTOVALTA owner notification: %s", error)
    with store.connection() as conn:
        state = "sent" if error is None else "queued" if retry and attempts + 1 < MAX_ATTEMPTS else "failed"
        delay = (15, 60, 300, 900, 3600)[min(attempts, 4)]
        updated = conn.execute("""UPDATE auto_parts_push_outbox SET status=%s,last_error=%s,
            next_attempt_at=now()+%s*interval '1 second',lease_until=NULL,lease_token=NULL,
            sent_at=CASE WHEN %s='sent' THEN now() ELSE sent_at END
            WHERE device_id=%s AND event_id=%s AND lease_token=%s RETURNING device_id""",
            (state, error, delay, state, device, event, token)).fetchone()
        if updated:
            conn.execute("""UPDATE auto_parts_push_devices SET last_error=%s,
                last_success_at=CASE WHEN %s='sent' THEN now() ELSE last_success_at END,
                enabled=CASE WHEN %s THEN false ELSE enabled END WHERE id=%s""", (error, state, gone, device))
            if gone:
                conn.execute("UPDATE auto_parts_push_outbox SET status='cancelled' WHERE device_id=%s AND status='queued'", (device,))
    return True


def run_worker(stop_event=None):
    while stop_event is None or not stop_event.is_set():
        _WAKE.clear()
        try:
            worked = process_one()
        except Exception as exc:
            logging.warning("AUTOVALTA notification worker: %s", type(exc).__name__)
            worked = False
        if not worked and (stop_event is None or not stop_event.is_set()):
            _WAKE.wait(60)


def handle(h):
    from auto_parts_api import admin, body, reply
    from auto_parts_origin import valid_origin
    path = urlsplit(h.path).path
    routes = {"/api/notifications/config", "/api/notifications/subscribe", "/api/notifications/device",
              "/api/notifications/unsubscribe", "/api/notifications/test"}
    if path not in routes:
        return False
    if h.command == "POST" and not valid_origin(h.headers.get("Origin", "")):
        reply(h, 403, {"error": "Neleistina užklausos kilmė."})
        return True
    if not admin(h):
        reply(h, 401, {"error": "Prisijunkite prie valdymo sistemos."})
        return True
    try:
        if path == "/api/notifications/config" and h.command == "GET":
            result = configuration()
        elif h.command == "POST" and path != "/api/notifications/config":
            function = {"subscribe": subscribe, "device": device_state, "unsubscribe": unsubscribe, "test": test_notification}[path.rsplit("/", 1)[1]]
            result = function(body(h, 4096))
        else:
            reply(h, 405, {"error": "Netinkamas užklausos būdas."})
            return True
        reply(h, 200, result)
    except NotificationLimit as exc:
        reply(h, 429, {"error": str(exc)})
    except NotificationError as exc:
        reply(h, 400, {"error": str(exc)})
    except (ValueError, TypeError, KeyError, UnicodeError):
        reply(h, 400, {"error": "Netinkama pranešimų užklausa."})
    except Exception as exc:
        logging.warning("AUTOVALTA notification settings unavailable: %s", type(exc).__name__)
        reply(h, 503, {"error": "Pranešimų nustatymai laikinai nepasiekiami. Bandykite dar kartą."})
    return True
