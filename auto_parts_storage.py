"""Durable inventory storage; never silently falls back to ephemeral disk."""
import os
import json
import uuid
import hashlib
from contextlib import contextmanager
from io import BytesIO
from threading import BoundedSemaphore
from PIL import Image, UnidentifiedImageError

MAX_IMAGE = 8 * 1024 * 1024
MAX_PIXELS = 32_000_000
_IMAGE_DECODER = BoundedSemaphore(1)

@contextmanager
def connection():
    import psycopg
    url = os.environ.get("AUTO_PARTS_DATABASE_URL")
    if not url:
        import logging
        logging.error("Auto Parts database connect failed: kind=missing_configuration")
        raise RuntimeError("Durable database is not configured")
    # Diagnose connection failures without emitting DSNs, SQL, photos or credentials.
    import logging
    try:
        conn = psycopg.connect(url, connect_timeout=5)
    except psycopg.Error as exc:
        # OperationalError may lack SQLSTATE; classify locally and log only fixed labels.
        message = str(exc).casefold()
        if "password authentication failed" in message: kind = "authentication_failed"
        elif "could not translate host name" in message or "name or service not known" in message: kind = "dns_failed"
        elif "timeout" in message or "timed out" in message: kind = "timeout"
        elif "connection refused" in message: kind = "connection_refused"
        elif "no pg_hba.conf entry" in message: kind = "access_denied"
        elif "does not exist" in message: kind = "database_or_role_missing"
        elif "invalid connection" in message or "invalid dsn" in message: kind = "invalid_configuration"
        else: kind = "other"
        logging.error("Auto Parts database connect failed: kind=%s sqlstate=%s", kind, exc.sqlstate or "none")
        raise
    with conn:
        yield conn

def initialize():
    with connection() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_inventory (
            id uuid PRIMARY KEY, payload jsonb NOT NULL,
            revision bigint NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now())""")
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_images (
            id text PRIMARY KEY, mime text NOT NULL, data bytea NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now())""")

def validate_image(data, mime):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_IMAGE:
        raise ValueError("Invalid image size")
    formats = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
    if not isinstance(mime, str) or mime not in formats:
        raise ValueError("Unsupported image")
    # Limit simultaneous decoding on the small free service; preserve original bytes.
    with _IMAGE_DECODER:
        try:
            with Image.open(BytesIO(data), formats=[formats[mime]]) as im:
                if im.width * im.height > MAX_PIXELS or getattr(im, "is_animated", False):
                    raise ValueError("Image must be a static photo, up to 32 megapixels")
                im.verify()
            with Image.open(BytesIO(data), formats=[formats[mime]]) as im:
                im.load()
        except (OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise ValueError("Invalid or damaged image") from exc

def put_image(data, mime):
    validate_image(data, mime)
    key = hashlib.sha256(data).hexdigest()
    with connection() as conn:
        conn.execute("INSERT INTO auto_parts_images (id,mime,data) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (key,mime,data))
    return key

def get_image(key):
    with connection() as conn:
        row = conn.execute("SELECT mime,data FROM auto_parts_images WHERE id=%s", (key,)).fetchone()
    return (row[0], bytes(row[1])) if row else None

def image_exists(key):
    """Check deletion across processes without transferring original bytes."""
    with connection() as conn:
        return conn.execute("SELECT 1 FROM auto_parts_images WHERE id=%s", (key,)).fetchone() is not None

def lock_image_references(conn, paths):
    """Keep every referenced image alive until its new reference commits.

    Inquiry erasure takes conflicting FOR UPDATE locks before checking all
    references. A photo removed before this lock must be uploaded again; no
    valuation or inventory row may commit a dangling link. Lock in hash order
    so overlapping galleries cannot deadlock each other.
    """
    import re
    if not isinstance(paths, list) or not paths or any(
            not isinstance(path, str) or not re.fullmatch(r"/api/image/[0-9a-f]{64}", path)
            for path in paths):
        raise ValueError("Invalid photos")
    keys = sorted({path.rsplit("/", 1)[-1] for path in paths})
    rows = conn.execute("SELECT id FROM auto_parts_images WHERE id=ANY(%s) ORDER BY id FOR KEY SHARE", (keys,)).fetchall()
    if [row[0] for row in rows] != keys:
        raise ValueError("Nuotrauka nebepasiekiama. Įkelkite ją dar kartą.")

class InventoryConflict(ValueError):
    """The same submission identifier cannot create a different item."""


def approve_valuation(key, data):
    """Approve an editable draft explicitly; never rely on provider approval flags."""
    import auto_parts_valuation_queue as queue
    from auto_parts_domain import owner_prices
    from auto_parts_finance import cost_fields, cost_audit, normalize as normalize_expense, initialize as initialize_finance
    from datetime import datetime, timezone
    key=queue.request_id(key)
    required={"review_id","edit_revision","name","description","market","quick"}
    optional={"kind","purchase_cost","purchased_on","initial_expense"}
    if not isinstance(data,dict) or not required.issubset(data) or set(data)-required-optional:
        raise ValueError("Invalid approval fields")
    review_id=queue.request_id(data["review_id"])
    revision=data["edit_revision"]
    if type(revision) is not int or revision<0: raise ValueError("Missing draft revision")
    name,description=data["name"],data["description"]
    if not isinstance(name,str) or not 1<=len(name.strip())<=200: raise ValueError("Invalid name")
    if not isinstance(description,str) or not 1<=len(description.strip())<=10000: raise ValueError("Invalid description")
    market,quick=owner_prices(data["market"],data["quick"])
    fields=dict(name=name.strip(),description=description.strip(),market=market/100,quick=quick/100)
    fields.update(cost_fields(data))
    expense=None
    if "initial_expense" in data:
        raw=data["initial_expense"]
        if not isinstance(raw,dict) or set(raw)!={"amount","date","note"}:
            raise ValueError("Netinkami papildomų išlaidų duomenys.")
        expense=normalize_expense(dict(raw,category="item_cost",activity="cars" if fields["kind"]=="car" else "parts",item_id=key))
    fingerprint_fields=dict(fields,review_id=review_id,edit_revision=revision)
    if expense is not None: fingerprint_fields["initial_expense"]=expense
    fingerprint=hashlib.sha256(json.dumps(fingerprint_fields,
        ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    with connection() as conn:
        queue.initialize(conn)
        row=conn.execute("""SELECT photos,rejected_at,status,draft_payload,edit_revision,recognition_payload,search_payload,upload_intent
            FROM auto_parts_valuation_queue WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: raise InventoryConflict("Nerastas vertinimo juodraštis.")
        existing=conn.execute("SELECT payload FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone()
        if existing:
            if existing[0].get("approval_fingerprint")!=fingerprint:
                raise InventoryConflict("Šis įrašas jau patvirtintas kitais duomenimis. Patikrinkite sandėlį.")
            return {"id":key,"duplicate":True}
        queue.check_edit_revision(revision,row[4])
        if row[1] is not None or row[2]=="completed": raise InventoryConflict("Juodraštis nebegalioja.")
        draft=row[3] or {}
        if draft.get("initial_expense") and expense is None:
            raise InventoryConflict("Juodraštyje yra papildomų išlaidų. Patvirtinkite jas arba išsaugokite juodraštį be jų.")
        if draft.get("review_id")!=review_id:
            raise InventoryConflict("Vertinimas pasikeitė. Peržiūrėkite naujausią juodraštį.")
        if (row[5] or {}).get("state") in ("pending","running") or (row[6] or {}).get("state") in ("queued","evaluating"):
            raise InventoryConflict("Vertinimas dar vyksta. Palaukite rezultato.")
        photos=row[0]
        if not isinstance(photos,list) or not 1<=len(photos)<=6: raise ValueError("Invalid photos")
        lock_image_references(conn, photos)
        # Approval may contain edits made since the draft was saved. As in
        # save_draft, evidence belongs to the exact reviewed quote, not merely
        # the same upload. Never attach old comparable sources to changed data.
        same_identity=(all(fields[field]==draft.get(field) for field in ("name","description"))
                       and fields["kind"]==draft.get("kind","part"))
        price_override=any(fields[field]!=draft.get(field) for field in ("market","quick"))
        same_quote=same_identity and not price_override
        payload=dict(fields,photo=photos[0],photos=photos,status="available",
            sources=draft.get("sources",[]) if same_quote else [],
            valuation_method="owner_confirmed",approval_fingerprint=fingerprint,
            approved_at=datetime.now(timezone.utc).isoformat(),
            suggested_market=draft.get("market") if same_identity else None,
            suggested_quick=draft.get("quick") if same_identity else None,
            suggestion_pricing_state=draft.get("pricing_state","priced") if same_identity else "needs_price",
            user_price_override=price_override)
        radar_id=(row[7] or {}).get("radar_id")
        if radar_id is not None:
            if fields["kind"]!="car": raise ValueError("Radaro registracija skirta automobiliui.")
            if "purchase_cost_cents" not in fields:
                raise ValueError("Nurodykite faktinę automobilio įsigijimo sumą ir datą (jei gautas nemokamai, įrašykite 0).")
            payload["radar_source_id"]=radar_id
            # Serialize the approval with radar feed reads and invalidate older
            # cursors when a candidate becomes an owned vehicle. This does not
            # assert that its original external listing has been closed.
            import auto_parts_radar as radar
            radar.initialize(conn)
            conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        conn.execute("INSERT INTO auto_parts_inventory (id,payload) VALUES (%s,%s::jsonb)",(key,json.dumps(payload,ensure_ascii=False)))
        if "purchase_cost_cents" in payload: cost_audit(conn,key,1,payload)
        if expense is not None:
            initialize_finance(conn)
            expense_id=str(uuid.uuid4())
            encoded=json.dumps(expense,ensure_ascii=False)
            conn.execute("INSERT INTO auto_parts_cashbook(id,payload) VALUES (%s,%s::jsonb)",(expense_id,encoded))
            conn.execute("INSERT INTO auto_parts_cashbook_audit(entry_id,revision,payload) VALUES (%s,1,%s::jsonb)",(expense_id,encoded))
        import auto_parts_publication as publication
        for platform in publication.PLATFORMS:
            publication.record_blocked(conn,key,platform,"publish",quick)
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='completed',note=NULL,
            recognition_payload=NULL,search_payload=NULL,updated_at=now() WHERE id=%s""",(key,))
    return {"id":key,"duplicate":False}


def insert_item(payload, request_id=None, search_id=None, edit_revision=None):
    key = str(uuid.UUID(request_id)) if request_id is not None else str(uuid.uuid4())
    with connection() as conn:
        # Manual fallback and the automated worker share the same request ID.
        # Lock the queue row first, just as the worker does, and never associate
        # a request with a different set of photos.
        queued = None
        if request_id is not None:
            from auto_parts_valuation_queue import initialize as initialize_queue, check_edit_revision
            initialize_queue(conn)
            queued = conn.execute(
                "SELECT photos,rejected_at,status,search_payload,draft_payload,edit_revision,recognition_payload,upload_intent FROM auto_parts_valuation_queue WHERE id=%s FOR UPDATE",
                (key,)).fetchone()
            if queued is not None and (queued[7] or {}).get("radar_id"):
                raise InventoryConflict("Radaro automobilį patvirtinkite per susietą juodraštį.")
            if queued is not None and queued[1] is not None:
                raise InventoryConflict("Rejected valuation request")
            if queued is not None and queued[0] != payload.get("photos"):
                raise InventoryConflict("Different photos for same valuation request")
            # Untouched pre-migration uploads may be pending without a
            # recognition payload yet. They must not bypass private review
            # through the legacy stock endpoint before a worker claims them.
            if (queued is not None and queued[2]!="completed"
                    and (queued[2]=="pending" or (queued[6] or {}).get("state") in ("pending", "running"))):
                raise InventoryConflict("Nuotraukos vertinimas dar vyksta.")
            # A different phone or tab may still show the previous quote.
            # Do not approve it while a new private search is outstanding.
            # Saving an explicitly reviewed draft cancels that search. An
            # already completed approval remains idempotent on network retry.
            if (queued is not None and queued[2] != "completed"
                    and (queued[3] or {}).get("state") in ("queued", "evaluating")):
                raise InventoryConflict("Vyksta naujas vertinimas. Palaukite rezultatų arba išsaugokite patikrintą juodraštį.")
            # The search ID is a revision fence, not a price source. A quote
            # from an older tab must not become stock after a newer search
            # finishes (or after a reviewed draft cancels that search).
            if queued is not None and queued[2] != "completed":
                check_edit_revision(edit_revision,queued[5])
                current_search = (queued[3] or {}).get("search_id") or (queued[4] or {}).get("review_id")
                if (not current_search or current_search != search_id
                        or (queued[3] or {}).get("state") == "failed"):
                    raise InventoryConflict("Vertinimas pasikeitė. Atverkite naujausią juodraštį ir patikrinkite kainas.")
            if queued is None:
                # A caller cannot escape the private review fence by inventing
                # a fresh request ID. Preserve exact legacy inventory retries,
                # but never create new stock from an unknown valuation ID.
                existing = conn.execute("SELECT payload FROM auto_parts_inventory WHERE id=%s", (key,)).fetchone()
                if existing is not None and existing[0] == payload and search_id is None and edit_revision is None:
                    return key
                raise InventoryConflict("Nerastas vertinimo juodraštis")
        lock_image_references(conn, payload.get("photos", [payload.get("photo")]))
        inserted = conn.execute(
            "INSERT INTO auto_parts_inventory (id,payload) VALUES (%s,%s::jsonb) ON CONFLICT (id) DO NOTHING RETURNING id",
            (key,json.dumps(payload,ensure_ascii=False))
        ).fetchone()
        if inserted is None:
            existing = conn.execute("SELECT payload FROM auto_parts_inventory WHERE id=%s", (key,)).fetchone()
            if existing is None or existing[0] != payload:
                raise InventoryConflict("Submission already exists with different data")
            return key
        from auto_parts_finance import cost_audit
        if "purchase_cost_cents" in payload: cost_audit(conn,key,1,payload)
        # Persist publication intentions atomically; never post without a verified connector.
        from auto_parts_domain import money
        import auto_parts_publication
        quick_cents = money(payload["quick"])
        if payload.get("status") == "available" and quick_cents > 0:
            for platform in auto_parts_publication.PLATFORMS:
                auto_parts_publication.record_blocked(conn, key, platform, "publish", quick_cents)
        if queued is not None:
            conn.execute("""UPDATE auto_parts_valuation_queue
                SET status='completed',note=NULL,updated_at=now() WHERE id=%s""", (key,))
    return key

def save_car_offer(key, offer, revision):
    """Owner-reviewed sale data; this does not queue publishing or open the site."""
    with connection() as conn:
        row=conn.execute("""UPDATE auto_parts_inventory
            SET payload=payload || %s::jsonb,revision=revision+1
            WHERE id=%s AND revision=%s AND payload->>'kind'='car' AND payload->>'status'='available'
            RETURNING revision""",(json.dumps(offer),key,revision)).fetchone()
        if not row:
            raise InventoryConflict("Missing current car or conflicting revision")
    return row[0]


def update_item(key, payload, revision):
    with connection() as conn:
        row = conn.execute("UPDATE auto_parts_inventory SET payload=%s::jsonb, revision=revision+1 WHERE id=%s AND revision=%s RETURNING revision", (json.dumps(payload,ensure_ascii=False),key,revision)).fetchone()
        if not row:
            raise InventoryConflict("Missing item or conflicting revision")
        # Record blocked price-sync intents atomically; never claim remote updates.
        if payload.get("status") == "available":
            from auto_parts_domain import money
            import auto_parts_publication
            cents = money(payload["quick"])
            auto_parts_publication.refresh_unpublished_intents(conn, key, cents)
            auto_parts_publication.record_price_update_intents(conn, key, cents)
        # Record closure intents atomically with sale; no external closure is claimed.
        if payload.get("status") == "sold":
            import auto_parts_publication
            from auto_parts_finance import sale_audit
            if payload.get("actual_price_cents") is not None and payload.get("sold_at"):
                sale_audit(conn,key,row[0],payload)
            auto_parts_publication.cancel_unsent_intents(conn, key)
            auto_parts_publication.record_sale_closures(conn, key)
    return row[0]

def correct_sale(key, actual_price_cents, revision):
    """Correct a factual amount without reopening a sold item or its listings."""
    from auto_parts_finance import sale_audit
    if type(revision) is not int or revision<1 or type(actual_price_cents) is not int or not 0<=actual_price_cents<=100000000:
        raise ValueError("Invalid sale correction")
    with connection() as conn:
        row=conn.execute("SELECT payload,revision FROM auto_parts_inventory WHERE id=%s FOR UPDATE",(key,)).fetchone()
        if not row or row[1]!=revision or row[0].get("status")!="sold" or not row[0].get("sold_at"):
            raise InventoryConflict("Sale changed or item not sold")
        payload=row[0]
        previous=payload.get("actual_price_cents")
        if previous==actual_price_cents:
            return revision
        payload["actual_price_cents"]=actual_price_cents
        updated=conn.execute("""UPDATE auto_parts_inventory SET payload=%s::jsonb,revision=revision+1
            WHERE id=%s AND revision=%s RETURNING revision""",(json.dumps(payload,ensure_ascii=False),key,revision)).fetchone()
        sale_audit(conn,key,updated[0],payload,previous,correction=True)
        return updated[0]

def update_cost(key, fields, revision):
    from auto_parts_finance import cost_audit
    with connection() as conn:
        row=conn.execute("""UPDATE auto_parts_inventory SET payload=(
            CASE WHEN payload->>'kind' IS DISTINCT FROM %s
              THEN payload - 'asking_price' - 'sdk' - 'sdk_reviewed' ELSE payload END
            ) || %s::jsonb,revision=revision+1 WHERE id=%s AND revision=%s RETURNING revision,payload""",
            (fields["kind"],json.dumps(fields),key,revision)).fetchone()
        if not row: raise InventoryConflict("Missing item or conflicting revision")
        cost_audit(conn,key,row[0],row[1])
        return row[0]

def list_items():
    with connection() as conn:
        rows = conn.execute("SELECT id,payload,revision FROM auto_parts_inventory ORDER BY created_at DESC").fetchall()
    return [dict(payload,id=str(key),revision=revision) for key,payload,revision in rows]


def reserve_login_attempt(client_address):
    """Persistent per-client throttle; never trust spoofable forwarded headers."""
    if not isinstance(client_address, str) or len(client_address) > 128:
        return False
    # Hash the address to avoid retaining raw client IPs.
    fingerprint = hashlib.sha256(client_address.encode("utf-8")).hexdigest()
    with connection() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_login_throttle_v2 (
            bucket bigint NOT NULL, fingerprint text NOT NULL,
            attempts integer NOT NULL,
            PRIMARY KEY (bucket, fingerprint))""")
        conn.execute("""DELETE FROM auto_parts_login_throttle_v2
            WHERE bucket < floor(extract(epoch from now()) / 900)::bigint - 1""")
        row = conn.execute("""INSERT INTO auto_parts_login_throttle_v2 (bucket, fingerprint, attempts)
            VALUES (floor(extract(epoch from now()) / 900)::bigint, %s, 1)
            ON CONFLICT (bucket, fingerprint) DO UPDATE
            SET attempts=auto_parts_login_throttle_v2.attempts+1
            WHERE auto_parts_login_throttle_v2.attempts < 5
            RETURNING attempts""", (fingerprint,)).fetchone()
        return row is not None
