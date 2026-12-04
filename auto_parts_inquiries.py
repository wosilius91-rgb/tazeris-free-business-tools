"""Durable customer inquiries, separate from stock and private valuation drafts.

No email, SMS, marketplace, or other outbound delivery is performed here. A
successful response means the inquiry transaction committed to PostgreSQL.
"""
import hashlib
import hmac
import json
import re
import unicodedata
import uuid

import auto_parts_storage as store

SERVICES = frozenset(("buy", "transport", "parts"))
STATUSES = frozenset(("new", "contacted", "done"))
MODES = frozenset(("private", "public"))
CONSENT_VERSION = "2026-12-04-v1"


class InquiryError(ValueError):
    status = 400


class InquiryConflict(InquiryError):
    status = 409


class InquiryNotFound(InquiryError):
    status = 404


class RateLimited(InquiryError):
    status = 429


def text_field(value, limit, label, *, required=False, multiline=False):
    if not isinstance(value, str) or len(value) > limit:
        raise InquiryError(f"Patikrinkite lauką „{label}“.")
    if any((ord(char) < 32 and (not multiline or char not in "\r\n\t"))
           or 127 <= ord(char) <= 159 for char in value):
        raise InquiryError(f"Patikrinkite lauką „{label}“.")
    value = unicodedata.normalize("NFC", value).strip()
    if required and not value:
        raise InquiryError(f"Užpildykite lauką „{label}“.")
    return value


def phone_number(value):
    value = text_field(value, 40, "Telefonas")
    if not value:
        return ""
    value = re.sub(r"[\s()\-]", "", value)
    if re.fullmatch(r"[08][0-9]{8}", value):
        value = "+370" + value[1:]
    elif re.fullmatch(r"370[0-9]{8}", value):
        value = "+" + value
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", value):
        raise InquiryError("Įrašykite telefono numerį su šalies kodu, pvz., +370…")
    return value


def email_address(value):
    value = text_field(value, 254, "El. paštas")
    if not value:
        return ""
    if value.count("@") != 1:
        raise InquiryError("Įrašykite tinkamą el. pašto adresą.")
    local, domain = value.rsplit("@", 1)
    if (not local or len(local) > 64 or local.startswith(".") or local.endswith(".")
            or ".." in local or re.search(r"[\s<>(),;:\\\[\]\"]", local)):
        raise InquiryError("Įrašykite tinkamą el. pašto adresą.")
    try:
        domain = domain.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise InquiryError("Įrašykite tinkamą el. pašto adresą.") from None
    labels = domain.split(".")
    if (len(labels) < 2 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
                              for x in labels)
            or not re.fullmatch(r"[a-z]{2,63}|xn--[a-z0-9-]{2,59}", labels[-1])):
        raise InquiryError("Įrašykite tinkamą el. pašto adresą.")
    result = local + "@" + domain
    if len(result) > 254:
        raise InquiryError("Įrašykite tinkamą el. pašto adresą.")
    return result


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value):
        raise InquiryError("Užklausos identifikatorius netinkamas. Atnaujinkite puslapį.")
    parsed = uuid.UUID(value)
    if parsed.int == 0:
        raise InquiryError("Užklausos identifikatorius netinkamas. Atnaujinkite puslapį.")
    return str(parsed)


def validate(data):
    required = {"request_id", "service", "name", "vehicle", "place", "consent"}
    optional = {"phone", "email", "notes", "item_id", "website"}
    if not isinstance(data, dict) or not required.issubset(data) or set(data) - required - optional:
        raise InquiryError("Patikrinkite užklausos laukus.")
    key = identifier(data["request_id"])
    if not isinstance(data["service"], str) or data["service"] not in SERVICES:
        raise InquiryError("Pasirinkite paslaugą.")
    name = text_field(data["name"], 100, "Vardas", required=True)
    if len(name) < 2:
        raise InquiryError("Įrašykite vardą (bent 2 simbolius).")
    phone = phone_number(data.get("phone", ""))
    email = email_address(data.get("email", ""))
    if not phone and not email:
        raise InquiryError("Įrašykite telefono numerį arba el. paštą, kad galėtume atsakyti.")
    if data["consent"] is not True:
        raise InquiryError("Patvirtinkite, kad susipažinote su privatumo informacija.")
    if text_field(data.get("website", ""), 200, "Papildomas laukas"):
        raise InquiryError("Užklausa nepriimta. Pabandykite dar kartą.")
    item_id = data.get("item_id")
    if item_id is not None:
        item_id = identifier(item_id)
        if data["service"] != "parts":
            raise InquiryError("Prekę galima susieti tik su autodalių užklausa.")
    payload = {
        "service": data["service"], "name": name, "phone": phone, "email": email,
        "vehicle": text_field(data["vehicle"], 120, "Automobilis arba detalė", required=True),
        "place": text_field(data["place"], 120, "Miestas arba maršrutas", required=True),
        "notes": text_field(data.get("notes", ""), 1000, "Papildoma informacija", multiline=True),
        "item_id": item_id, "consent": True,
    }
    return key, payload


def initialize(conn):
    # CREATE INDEX, even with IF NOT EXISTS, takes a table ShareLock. Keeping
    # that lock while waiting for a per-request advisory lock can deadlock a
    # duplicate submission whose first transaction needs RowExclusiveLock.
    # Existing schemas therefore take no DDL locks. At first creation, all
    # callers take the same schema lock before any table or request locks and
    # recheck after waiting for the creating transaction to commit.
    objects = "SELECT to_regclass('auto_parts_inquiries'), to_regclass('auto_parts_inquiry_throttle'), to_regclass('auto_parts_inquiries_recent')"
    if all(conn.execute(objects).fetchone()):
        return
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('autovalta-inquiries-schema-v1',0))")
    if all(conn.execute(objects).fetchone()):
        return
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_inquiries (
        id uuid PRIMARY KEY,
        reference text NOT NULL UNIQUE,
        payload jsonb NOT NULL,
        payload_hash text NOT NULL CHECK (length(payload_hash)=64),
        mode text NOT NULL CHECK (mode IN ('private','public')),
        source text NOT NULL CHECK (source IN ('private_internal','public_customer')),
        status text NOT NULL DEFAULT 'new' CHECK (status IN ('new','contacted','done')),
        revision bigint NOT NULL DEFAULT 1 CHECK (revision>0),
        consent_version text NOT NULL,
        consent_at timestamptz NOT NULL DEFAULT now(),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CHECK ((mode='private' AND source='private_internal') OR
               (mode='public' AND source='public_customer'))
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS auto_parts_inquiries_recent
        ON auto_parts_inquiries (created_at DESC, id DESC)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_inquiry_throttle (
        bucket bigint NOT NULL, fingerprint text NOT NULL,
        attempts integer NOT NULL CHECK (attempts>0),
        PRIMARY KEY (bucket,fingerprint)
    )""")


def _fingerprint(value):
    from auto_parts_auth import _secret
    return hmac.new(_secret(), ("website-inquiry:" + value).encode("utf-8"), hashlib.sha256).hexdigest()


def _reserve(conn, client_address, payload):
    if not isinstance(client_address, str) or not client_address or len(client_address) > 128:
        raise InquiryError("Nepavyko patvirtinti užklausos. Pabandykite vėliau.")
    # Use the network peer, never client-supplied forwarding headers. HMAC keeps
    # addresses and contact details out of the short-lived rate-limit ledger.
    # Reverse proxies may share a peer across customers, so this is a generous
    # network ceiling, not a claim that the peer identifies one customer.
    keys = [("peer:" + client_address, 120)]
    if payload["phone"]:
        keys.append(("phone:" + payload["phone"], 5))
    if payload["email"]:
        keys.append(("email:" + payload["email"].casefold(), 5))
    conn.execute("""DELETE FROM auto_parts_inquiry_throttle
        WHERE bucket < floor(extract(epoch from now()) / 900)::bigint - 1""")
    # Stable lock order also covers concurrent submissions sharing two contacts.
    for fingerprint, limit in sorted((_fingerprint(key), limit) for key, limit in keys):
        row = conn.execute("""INSERT INTO auto_parts_inquiry_throttle (bucket,fingerprint,attempts)
            VALUES (floor(extract(epoch from now()) / 900)::bigint,%s,1)
            ON CONFLICT (bucket,fingerprint) DO UPDATE
            SET attempts=auto_parts_inquiry_throttle.attempts+1
            WHERE auto_parts_inquiry_throttle.attempts < %s
            RETURNING attempts""", (fingerprint, limit)).fetchone()
        if row is None:
            raise RateLimited("Per daug užklausų. Pabandykite po 15 minučių.")


def _item_snapshot(conn, payload):
    if payload["item_id"] is None:
        return None
    row = conn.execute("SELECT payload FROM auto_parts_inventory WHERE id=%s FOR SHARE",
                       (payload["item_id"],)).fetchone()
    if row is None:
        raise InquiryNotFound("Prekė nerasta. Atnaujinkite katalogą.")
    item = row[0]
    if item.get("status") != "available" or item.get("website_visible") is False:
        raise InquiryConflict("Šios prekės užklausos nebepriimamos. Atnaujinkite katalogą.")
    return {key: item[key] for key in ("name", "quick", "kind") if key in item}


def _receipt(key, reference, mode, duplicate):
    return {"ok": True, "id": str(key), "reference": reference, "mode": mode, "duplicate": duplicate}


def create(data, *, mode="private", client_address="", config=None):
    key, payload = validate(data)
    if mode not in MODES:
        raise InquiryError("Netinkamas užklausos režimas.")
    digest = hashlib.sha256(json.dumps(
        {"payload": payload, "mode": mode}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    with store.connection() as conn:
        initialize(conn)
        # Serialise by request ID before looking up or throttling a retry.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
        existing = conn.execute("SELECT payload_hash,reference,mode FROM auto_parts_inquiries WHERE id=%s",
                                (key,)).fetchone()
        if existing is not None:
            if not hmac.compare_digest(existing[0], digest):
                raise InquiryConflict("Ši užklausa jau išsaugota kitais duomenimis. Atnaujinkite formą.")
            return _receipt(key, existing[1], existing[2], True)
        if mode == "public":
            # The HTTP layer supplies freshly read configuration. Do not infer
            # permission from a client field or enable future services early.
            if not isinstance(config, dict) or config.get("services", {}).get(payload["service"]) is not True:
                raise InquiryConflict("Šios paslaugos užklausos šiuo metu nepriimamos.")
            _reserve(conn, client_address, payload)
        snapshot = _item_snapshot(conn, payload)
        stored = dict(payload)
        if snapshot is not None:
            stored["item_snapshot"] = snapshot
        source = "private_internal" if mode == "private" else "public_customer"
        reference = "AV-" + uuid.UUID(key).hex[:12].upper()
        # UUID remains the authoritative identifier. Include a deterministic
        # suffix if the shorter human-readable reference already exists.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("inquiry-reference:" + reference,))
        if conn.execute("SELECT 1 FROM auto_parts_inquiries WHERE reference=%s", (reference,)).fetchone():
            reference = "AV-" + uuid.UUID(key).hex.upper()
        conn.execute("""INSERT INTO auto_parts_inquiries
            (id,reference,payload,payload_hash,mode,source,consent_version)
            VALUES (%s,%s,%s::jsonb,%s,%s,%s,%s)""",
            (key, reference, json.dumps(stored, ensure_ascii=False), digest, mode, source, CONSENT_VERSION))
    return _receipt(key, reference, mode, False)


_SELECT = "id,reference,payload,mode,source,status,revision,created_at,updated_at,consent_at"


def _row(row):
    key, reference, payload, mode, source, status, revision, created, updated, consent = row
    fields = ("service", "name", "phone", "email", "vehicle", "place", "notes", "item_id", "item_snapshot")
    return dict({name: payload[name] for name in fields if name in payload}, id=str(key),
                reference=reference, mode=mode, source=source, status=status, revision=revision,
                created_at=created.isoformat(), updated_at=updated.isoformat(), consent_at=consent.isoformat())


def list_requests(*, status=None, mode=None, service=None, q="", limit=100, offset=0):
    if status is not None and (not isinstance(status, str) or status not in STATUSES):
        raise InquiryError("Netinkama užklausų būsena.")
    if mode is not None and (not isinstance(mode, str) or mode not in MODES):
        raise InquiryError("Netinkamas užklausų režimas.")
    if service is not None and (not isinstance(service, str) or service not in SERVICES):
        raise InquiryError("Netinkama paslauga.")
    q = text_field(q, 120, "Paieška")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 10000:
        raise InquiryError("Netinkamas užklausų puslapis.")
    clauses, values = [], []
    if status is not None:
        clauses.append("status=%s")
        values.append(status)
    if mode is not None:
        clauses.append("mode=%s")
        values.append(mode)
    if service is not None:
        clauses.append("payload->>'service'=%s")
        values.append(service)
    if q:
        clauses.append("concat_ws(' ',reference,payload->>'name',payload->>'phone',"
                       "payload->>'email',payload->>'vehicle',payload->>'place') ILIKE %s")
        # Search text is literal, including percent signs and underscores.
        values.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with store.connection() as conn:
        initialize(conn)
        rows = conn.execute("SELECT " + _SELECT + " FROM auto_parts_inquiries" + where +
                            " ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
                            (*values, limit + 1, offset)).fetchall()
    has_more = len(rows) > limit
    return {"inquiries": [_row(row) for row in rows[:limit]], "limit": limit, "offset": offset,
            "has_more": has_more, "next_offset": offset + limit if has_more and offset + limit <= 10000 else None}


def update_status(key, data):
    key = identifier(key)
    if (not isinstance(data, dict) or set(data) != {"status", "revision"}
            or not isinstance(data["status"], str) or data["status"] not in STATUSES
            or type(data["revision"]) is not int or data["revision"] < 1):
        raise InquiryError("Netinkama būsena arba užklausos versija.")
    with store.connection() as conn:
        initialize(conn)
        row = conn.execute("UPDATE auto_parts_inquiries SET status=%s,revision=revision+1,updated_at=now() "
                           "WHERE id=%s AND revision=%s RETURNING " + _SELECT,
                           (data["status"], key, data["revision"])).fetchone()
        if row is None:
            if conn.execute("SELECT 1 FROM auto_parts_inquiries WHERE id=%s", (key,)).fetchone() is None:
                raise InquiryNotFound("Užklausa nerasta.")
            raise InquiryConflict("Užklausa jau pakeista kitame lange. Atnaujinkite sąrašą.")
    return {"ok": True, "inquiry": _row(row)}
