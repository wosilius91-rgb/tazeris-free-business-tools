"""Durable customer inquiries, separate from stock and private valuation drafts.

No email, SMS or marketplace delivery is performed here. Public inquiries may
enqueue an owner notification in the same transaction; delivery happens in a
separate worker only after the owner has opted in on their own device. A
successful response means the inquiry transaction committed to PostgreSQL.
"""
import base64
import binascii
import hashlib
import hmac
import json
import re
import unicodedata
import uuid
from io import BytesIO
from threading import BoundedSemaphore
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

import auto_parts_storage as store

SERVICES = frozenset(("buy", "transport", "parts"))
STATUSES = frozenset(("new", "contacted", "done"))
MODES = frozenset(("private", "public"))
# Historical transport/database names are retained for compatible form retries.
# This records acknowledgement of the privacy notice, not blanket legal consent.
CONSENT_VERSION = "2026-12-05-v2"
MAX_PHOTOS = 3
MAX_PHOTO_BYTES = 1024 * 1024
MAX_PHOTO_DIMENSION = 1600
MAX_REQUEST_BYTES = 5 * 1024 * 1024
PHOTO_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
_PHOTO_DECODER = BoundedSemaphore(1)


class InquiryError(ValueError):
    status = 400


class InquiryConflict(InquiryError):
    status = 409


class InquiryNotFound(InquiryError):
    status = 404


class InquiryErased(InquiryError):
    status = 410

    def __init__(self):
        super().__init__("Šios užklausos asmens duomenys jau ištrinti. Atnaujinkite sąrašą.")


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


def photo_specs(value):
    """Check transport bounds before decoding any customer-supplied image."""
    if not isinstance(value, list) or len(value) > MAX_PHOTOS:
        raise InquiryError("Pridėkite ne daugiau kaip 3 nuotraukas.")
    max_encoded = 4 * ((MAX_PHOTO_BYTES + 2) // 3)
    for photo in value:
        if (not isinstance(photo, dict) or set(photo) != {"mime", "data"}
                or not isinstance(photo["mime"], str) or photo["mime"] not in PHOTO_FORMATS
                or not isinstance(photo["data"], str) or not 0 < len(photo["data"]) <= max_encoded):
            raise InquiryError("Nuotraukos formatas arba dydis netinkamas. Viena nuotrauka gali būti iki 1 MB.")
    return value


def decode_photos(value):
    decoded = []
    for photo in photo_specs(value):
        try:
            raw = base64.b64decode(photo["data"], validate=True)
        except (ValueError, binascii.Error):
            raise InquiryError("Nepavyko perskaityti nuotraukos. Pasirinkite ją dar kartą.") from None
        if not 0 < len(raw) <= MAX_PHOTO_BYTES:
            raise InquiryError("Viena nuotrauka gali būti iki 1 MB.")
        decoded.append({"mime": photo["mime"], "raw": raw,
                        "source_hash": hashlib.sha256(raw).hexdigest()})
    return decoded


def prepare_photos(decoded):
    """Verify, orient and strip metadata before storing bounded JPEG bytes.

    The request hash binds the original transmitted bytes, not a lossy image
    conversion. This runs only after checking idempotency and public throttles.
    No database writes occur until all attachments have passed validation.
    """
    if not decoded:
        return []
    if not _PHOTO_DECODER.acquire(timeout=2):
        raise RateLimited("Nuotraukų apdorojimas užimtas. Pabandykite dar kartą.")
    try:
        prepared = []
        for photo in decoded:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", Image.DecompressionBombWarning)
                    with Image.open(BytesIO(photo["raw"]), formats=[PHOTO_FORMATS[photo["mime"]]]) as im:
                        if (not 0 < im.width <= MAX_PHOTO_DIMENSION
                                or not 0 < im.height <= MAX_PHOTO_DIMENSION
                                or getattr(im, "is_animated", False)):
                            raise InquiryError("Nuotrauka per didelė arba animuota. Pasirinkite ją iš naujo formoje.")
                        im.verify()
                    with Image.open(BytesIO(photo["raw"]), formats=[PHOTO_FORMATS[photo["mime"]]]) as im:
                        im.load()
                        oriented = ImageOps.exif_transpose(im).convert("RGBA")
                        white = Image.new("RGBA", oriented.size, (255, 255, 255, 255))
                        white.alpha_composite(oriented)
                        rgb = white.convert("RGB")
                        # A fresh pixel-only image carries no EXIF, GPS, ICC,
                        # comment, filename or other client image metadata.
                        clean = Image.frombytes("RGB", rgb.size, rgb.tobytes())
                for quality in (85, 75, 65, 55, 45, 35):
                    output = BytesIO()
                    clean.save(output, format="JPEG", quality=quality, optimize=True)
                    data = output.getvalue()
                    if len(data) <= MAX_PHOTO_BYTES:
                        break
                else:
                    raise InquiryError("Nepavyko paruošti nuotraukos. Pasirinkite mažesnį failą.")
            except InquiryError:
                raise
            except (OSError, ValueError, SyntaxError, UnidentifiedImageError,
                    Image.DecompressionBombError, Image.DecompressionBombWarning):
                raise InquiryError("Nuotrauka pažeista arba jos formatas netinkamas. Pasirinkite kitą failą.") from None
            key = hashlib.sha256(data).hexdigest()
            prepared.append({"id": key, "mime": "image/jpeg", "data": data,
                             "path": "/api/image/" + key})
        return prepared
    finally:
        _PHOTO_DECODER.release()


def validate(data):
    required = {"request_id", "service", "name", "vehicle", "place", "consent"}
    optional = {"phone", "email", "notes", "item_id", "website", "photos"}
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
    photo_specs(data.get("photos", []))
    item_id = data.get("item_id")
    if item_id is not None:
        item_id = identifier(item_id)
        if data["service"] != "parts":
            raise InquiryError("Prekę galima susieti tik su autodalių užklausa.")
    payload = {
        "service": data["service"], "name": name, "phone": phone, "email": email,
        # Match the inventory name limit so a linked product fits without truncation.
        "vehicle": text_field(data["vehicle"], 200, "Automobilis arba detalė", required=True),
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
    decoded = decode_photos(data.get("photos", []))
    fingerprint = {"payload": payload, "mode": mode}
    if decoded:
        # Preserve the digest of historical no-photo requests unchanged.
        fingerprint["photos"] = [{"mime": item["mime"], "sha256": item["source_hash"]}
                                 for item in decoded]
    digest = hashlib.sha256(json.dumps(
        fingerprint, ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    with store.connection() as conn:
        initialize(conn)
        # Serialise by request ID before looking up or throttling a retry.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
        existing = conn.execute("SELECT payload_hash,reference,mode,payload ? 'erased_at' FROM auto_parts_inquiries WHERE id=%s",
                                (key,)).fetchone()
        if existing is not None:
            if existing[3]:
                raise InquiryErased()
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
        prepared = prepare_photos(decoded)
        stored = dict(payload)
        if prepared:
            stored["photo_paths"] = [photo["path"] for photo in prepared]
        if snapshot is not None:
            stored["item_snapshot"] = snapshot
        source = "private_internal" if mode == "private" else "public_customer"
        reference = "AV-" + uuid.UUID(key).hex[:12].upper()
        # UUID remains the authoritative identifier. Include a deterministic
        # suffix if the shorter human-readable reference already exists.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("inquiry-reference:" + reference,))
        if conn.execute("SELECT 1 FROM auto_parts_inquiries WHERE reference=%s", (reference,)).fetchone():
            reference = "AV-" + uuid.UUID(key).hex.upper()
        # Sorted insertion order avoids deadlocks across inquiries attaching
        # the same pictures in different gallery orders. Every image and the
        # inquiry commit together; a failed inquiry leaves no orphan images.
        unique_photos = {photo["id"]: photo for photo in prepared}
        for photo_key in sorted(unique_photos):
            photo = unique_photos[photo_key]
            conn.execute("INSERT INTO auto_parts_images (id,mime,data) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                         (photo["id"], photo["mime"], photo["data"]))
        if prepared:
            store.lock_image_references(conn, stored["photo_paths"])
        conn.execute("""INSERT INTO auto_parts_inquiries
            (id,reference,payload,payload_hash,mode,source,consent_version)
            VALUES (%s,%s,%s::jsonb,%s,%s,%s,%s)""",
            (key, reference, json.dumps(stored, ensure_ascii=False), digest, mode, source, CONSENT_VERSION))
        if mode == "public":
            import auto_parts_notifications as notifications
            notifications.enqueue_inquiry(conn, key)
    if mode == "public":
        notifications.wake()
    return _receipt(key, reference, mode, False)


_SELECT = "id,reference,payload,mode,source,status,revision,created_at,updated_at,consent_at"


def _row(row):
    key, reference, payload, mode, source, status, revision, created, updated, consent = row
    result = dict(id=str(key), reference=reference, mode=mode, source=source, status=status,
                  revision=revision, created_at=created.isoformat(), updated_at=updated.isoformat(),
                  erased_at=payload.get("erased_at"))
    if "erased_at" in payload:
        # A tombstone is an explicit allowlist. Do not accidentally return an
        # old contact, photograph or item snapshot added to a legacy payload.
        return dict(result, photos=[])
    fields = ("service", "name", "phone", "email", "vehicle", "place", "notes", "item_id", "item_snapshot")
    photos = payload.get("photo_paths", [])
    photos = ([path for path in photos if isinstance(path, str)
               and re.fullmatch(r"/api/image/[0-9a-f]{64}", path)][:MAX_PHOTOS]
              if isinstance(photos, list) else [])
    return dict(result, **{name: payload[name] for name in fields if name in payload},
                photos=photos, consent_at=consent.isoformat())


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
                           "WHERE id=%s AND revision=%s AND NOT (payload ? 'erased_at') RETURNING " + _SELECT,
                           (data["status"], key, data["revision"])).fetchone()
        if row is None:
            existing = conn.execute("SELECT payload ? 'erased_at' FROM auto_parts_inquiries WHERE id=%s", (key,)).fetchone()
            if existing is None:
                raise InquiryNotFound("Užklausa nerasta.")
            if existing[0]:
                raise InquiryErased()
            raise InquiryConflict("Užklausa jau pakeista kitame lange. Atnaujinkite sąrašą.")
    return {"ok": True, "inquiry": _row(row)}


def _erase_attachments(conn, inquiry_id, payload):
    """Delete only attachment bytes with no other committed application use.

    New inquiry, stock and valuation references take FOR KEY SHARE locks on
    the same rows. Once our FOR UPDATE locks are acquired, each fresh query
    sees writers which committed before those locks, while later writers wait
    and must reject a deleted image. Reference scans deliberately take no row
    locks on stock or valuations, whose writers may already hold those rows.
    """
    paths = payload.get("photo_paths", [])
    if not isinstance(paths, list):
        return [], 0
    keys = sorted({path.rsplit("/", 1)[-1] for path in paths
                   if isinstance(path, str) and re.fullmatch(r"/api/image/[0-9a-f]{64}", path)})
    if not keys:
        return [], 0
    rows = conn.execute("SELECT id FROM auto_parts_images WHERE id=ANY(%s) ORDER BY id FOR UPDATE", (keys,)).fetchall()
    has_queue = conn.execute("SELECT to_regclass('auto_parts_valuation_queue')").fetchone()[0] is not None
    removed, shared = [], 0
    for (image_id,) in rows:
        path = "/api/image/" + image_id
        gallery = json.dumps([path])
        protected = conn.execute("""SELECT EXISTS(
            SELECT 1 FROM auto_parts_inventory WHERE payload->>'photo'=%s OR payload->'photos' @> %s::jsonb
            ) OR EXISTS(
            SELECT 1 FROM auto_parts_inquiries WHERE id<>%s AND payload->'photo_paths' @> %s::jsonb
            )""", (path, gallery, inquiry_id, gallery)).fetchone()[0]
        if not protected and has_queue:
            protected = conn.execute("SELECT EXISTS(SELECT 1 FROM auto_parts_valuation_queue WHERE photos @> %s::jsonb)",
                                     (gallery,)).fetchone()[0]
        if protected:
            shared += 1
        else:
            removed.append(image_id)
    if removed:
        conn.execute("DELETE FROM auto_parts_images WHERE id=ANY(%s)", (removed,))
    return removed, shared


def erase(key, data):
    """Erase one completed inquiry's personal data after explicit owner review.

    The non-content tombstone keeps only the request's administrative identity
    and timestamps so an old form retry cannot restore erased personal data.
    No automatic retention policy, bulk deletion, or financial change occurs.
    """
    key = identifier(key)
    if (not isinstance(data, dict) or set(data) != {"revision", "confirm"}
            or type(data["revision"]) is not int or data["revision"] < 1
            or data["confirm"] is not True):
        raise InquiryError("Patvirtinkite duomenų ištrynimą ir atnaujinkite užklausos versiją.")
    with store.connection() as conn:
        initialize(conn)
        # Use the same per-ID fence as create(), then lock the status/revision.
        # A retry cannot reinsert content between the check and the tombstone.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
        existing = conn.execute("SELECT " + _SELECT + " FROM auto_parts_inquiries WHERE id=%s FOR UPDATE", (key,)).fetchone()
        if existing is None:
            raise InquiryNotFound("Užklausa nerasta.")
        payload = existing[2]
        if "erased_at" in payload:
            raise InquiryErased()
        if existing[6] != data["revision"]:
            raise InquiryConflict("Užklausa jau pakeista kitame lange. Atnaujinkite sąrašą.")
        if existing[5] != "done":
            raise InquiryConflict("Asmens duomenis galima ištrinti tik užbaigus užklausą.")

        removed, shared = _erase_attachments(conn, key, payload)

        # Remove idle contact fingerprints as well as the original payload
        # digest. A rate bucket concurrently reserved by a new submission has
        # no inquiry linkage and remains that submission's security counter.
        # Never wait for its lock while holding images: create() reserves rate
        # buckets before images, so a blocking DELETE would invert lock order.
        contact_keys = []
        if payload.get("phone"):
            contact_keys.append(_fingerprint("phone:" + payload["phone"]))
        if payload.get("email"):
            contact_keys.append(_fingerprint("email:" + payload["email"].casefold()))
        if contact_keys:
            conn.execute("""WITH idle AS (
                SELECT bucket,fingerprint FROM auto_parts_inquiry_throttle
                WHERE fingerprint=ANY(%s) FOR UPDATE SKIP LOCKED
            ) DELETE FROM auto_parts_inquiry_throttle target USING idle
              WHERE target.bucket=idle.bucket AND target.fingerprint=idle.fingerprint""", (contact_keys,))
        if conn.execute("SELECT to_regclass('auto_parts_push_outbox')").fetchone()[0] is not None:
            # Deleting also invalidates a leased worker's completion token;
            # already transmitted generic notifications cannot be recalled.
            conn.execute("DELETE FROM auto_parts_push_outbox WHERE event_id=%s AND kind='inquiry'", (key,))

        row = conn.execute("""UPDATE auto_parts_inquiries SET
            payload=jsonb_build_object('erased_at',now()), payload_hash=%s,
            consent_version='',consent_at=now(),revision=revision+1,updated_at=now()
            WHERE id=%s RETURNING """ + _SELECT, ("0" * 64, key)).fetchone()
    if removed:
        from auto_parts_image_delivery import invalidate_photos
        invalidate_photos(removed)
    return {"ok": True, "inquiry": _row(row),
            "erasure": {"deleted_photos": len(removed), "retained_shared_photos": shared}}
