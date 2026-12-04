"""Durable private valuation queue. Worker results arrive through the authorized
Render environment connector, never a public endpoint or a public GitHub commit."""
import os, json, uuid, base64, re
from io import BytesIO
from PIL import Image, ImageOps
import auto_parts_storage as store
from auto_parts_domain import money, comparable_listing_key, validate_valuation

_UNCHANGED = object()

def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_valuation_queue (
        id uuid PRIMARY KEY, photos jsonb NOT NULL, previews jsonb NOT NULL,
        status text NOT NULL DEFAULT 'pending', note text,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CHECK(status IN ('pending','completed','needs_review')))""")
    # Additive migration; preserve inventory and old queue rows. A ready draft
    # uses the non-pending needs_review storage state, with a private payload.
    if not conn.execute("""SELECT 1 FROM information_schema.columns
        WHERE table_schema=current_schema() AND table_name='auto_parts_valuation_queue'
        AND column_name='draft_payload'""").fetchone():
        conn.execute("ALTER TABLE auto_parts_valuation_queue ADD COLUMN IF NOT EXISTS draft_payload jsonb")

    # Rejection and manual identification are private, additive fields.
    for column, kind in (("rejected_at", "timestamptz"), ("identity_payload", "jsonb"), ("search_payload", "jsonb"), ("label_payload", "jsonb"), ("edit_revision", "bigint NOT NULL DEFAULT 0")):
        if not conn.execute("""SELECT 1 FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='auto_parts_valuation_queue'
            AND column_name=%s""", (column,)).fetchone():
            conn.execute("ALTER TABLE auto_parts_valuation_queue ADD COLUMN IF NOT EXISTS "+column+" "+kind)

def request_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",value):
        raise ValueError("Invalid request ID")
    return value

def preview(data):
    # The original remains in the image table. A bounded private JPEG makes
    # authorized SQL retrieval practical without returning megabytes per photo.
    with store._IMAGE_DECODER, Image.open(BytesIO(data)) as original:
        if original.width * original.height > store.MAX_PIXELS or getattr(original, "is_animated", False):
            raise ValueError("Invalid preview image")
        image=ImageOps.exif_transpose(original)
        image.thumbnail((768,768))
        image=image.convert("RGB")
        for size in (768,600,480,360):
            image.thumbnail((size,size))
            out=BytesIO()
            image.save(out,"JPEG",quality=50,optimize=True)
            if out.tell()<=45000:
                return base64.b64encode(out.getvalue()).decode("ascii")
    raise ValueError("Preview too large")

def enqueue_details(key, photos, hint=""):
    """Save photos and a known identity's search atomically, before HTTP acknowledgement.
    The hint is supplied by the administrator, not inferred from the image.
    Replaying the upload cannot restart or overwrite an existing draft.
    """
    key=request_id(key)
    if not isinstance(hint,str) or len(hint.strip())>200:
        raise ValueError("Invalid name")
    hint=hint.strip()
    if hint and len(hint)<3:
        raise ValueError("Search query too short")
    identity={"name":hint,"description":""} if hint else None
    search=None
    if identity:
        from datetime import datetime, timezone
        search=dict(state="queued",name=hint,search_id=str(uuid.uuid4()),
                    queued_at=datetime.now(timezone.utc).timestamp())
    query="""SELECT photos,CASE WHEN rejected_at IS NOT NULL THEN 'rejected'
        WHEN status='needs_review' AND draft_payload IS NOT NULL THEN 'ready'
        ELSE status END,identity_payload,search_payload - 'token',label_payload,draft_payload,edit_revision
        FROM auto_parts_valuation_queue WHERE id=%s"""
    def response(row):
        if row[0]!=photos: raise store.InventoryConflict("Different photos for same request")
        result=dict(status=row[1],edit_revision=row[6])
        if row[1] not in ("completed","rejected"):
            if row[2] is not None: result["identity"]=row[2]
            if row[3] is not None: result["search"]=row[3]
            if row[4] is not None: result["labels"]=row[4]
            if row[1]=="ready" and row[5] is not None: result["draft"]=row[5]
        return result
    with store.connection() as conn:
        initialize(conn)
        existing=conn.execute(query,(key,)).fetchone()
        if existing: return response(existing)
    previews=[]
    label_results=[]
    for path in photos:
        photo=store.get_image(path.rsplit("/",1)[1])
        if photo is None: raise ValueError("Missing photo")
        encoded=preview(photo[1])
        previews.append(encoded)
        # Keep the original in durable storage. A bounded second pass may
        # recover a different label missed by the compressed preview.
        if not identity:
            from auto_parts_labels import photo_label_candidates
            label_results.append(photo_label_candidates(encoded, photo[1]))
    # A decoded serial number is not an OEM; administrator selection is required.
    labels=None
    if not identity:
        from auto_parts_labels import merge_candidates
        labels=merge_candidates(label_results)
    with store.connection() as conn:
        initialize(conn)
        conn.execute("""INSERT INTO auto_parts_valuation_queue
            (id,photos,previews,status,identity_payload,search_payload,label_payload)
            VALUES (%s,%s::jsonb,%s::jsonb,%s,%s::jsonb,%s::jsonb,%s::jsonb)
            ON CONFLICT(id) DO NOTHING""",
            (key,json.dumps(photos),json.dumps(previews),
             "needs_review" if identity else "pending",
             json.dumps(identity,ensure_ascii=False) if identity else None,
             json.dumps(search,ensure_ascii=False) if search else None,
             json.dumps(labels,ensure_ascii=False) if labels is not None else None))
        return response(conn.execute(query,(key,)).fetchone())

def enqueue(key, photos):
    return enqueue_details(key,photos)["status"]

def list_requests(focus=None):
    # Keep a currently open draft visible even after it falls outside the history window.
    if focus is not None: focus=request_id(focus)
    with store.connection() as conn:
        initialize(conn)
        rows=conn.execute("""WITH jobs AS (
            SELECT q.id,CASE WHEN i.id IS NOT NULL THEN 'completed'
                WHEN q.rejected_at IS NOT NULL THEN 'rejected'
                WHEN q.status='needs_review' AND q.draft_payload IS NOT NULL THEN 'ready'
                ELSE q.status END AS status,
                q.note,q.photos,q.created_at,q.updated_at,q.edit_revision,
                CASE WHEN i.id IS NULL AND q.rejected_at IS NULL THEN q.search_payload - 'token' ELSE NULL END AS search,
                CASE WHEN i.id IS NULL AND q.rejected_at IS NULL THEN q.draft_payload ELSE NULL END AS draft,
                CASE WHEN i.id IS NULL AND q.rejected_at IS NULL THEN q.identity_payload ELSE NULL END AS identity,
                CASE WHEN i.id IS NULL AND q.rejected_at IS NULL THEN q.label_payload ELSE NULL END AS labels
            FROM auto_parts_valuation_queue q LEFT JOIN auto_parts_inventory i ON i.id=q.id
        ), ranked AS (
            SELECT *,ROW_NUMBER() OVER (PARTITION BY status ORDER BY
                CASE WHEN status='pending' THEN created_at END ASC,
                updated_at DESC,id ASC) AS position
            FROM jobs
        )
        SELECT id,status,note,photos,created_at,draft,identity,search,labels,edit_revision FROM ranked
        WHERE position<=50 OR id=%s::uuid
        ORDER BY CASE status WHEN 'ready' THEN 0 WHEN 'needs_review' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END,position""",(focus,)).fetchall()
        return [dict(id=str(k),status=s,note=n,photo=p[0],photos=p,created_at=t.isoformat(),draft=d,identity=identity,search=search,labels=labels,edit_revision=revision)
                for k,s,n,p,t,d,identity,search,labels,revision in rows]

def check_edit_revision(expected, actual):
    # Older clients omit the optional fence; current browser always sends it.
    if expected is not None:
        if type(expected) is not int or expected < 0:
            raise ValueError("Invalid draft revision")
        if expected != actual:
            raise store.InventoryConflict("Juodraštis pakeistas kitame lange. Atverkite naujausią juodraštį iš sąrašo.")

def edit_identity(key, name, description, review=_UNCHANGED, expected_revision=None):
    key=request_id(key)
    if not isinstance(name,str) or not 1<=len(name.strip())<=200:
        raise ValueError("Invalid name")
    if not isinstance(description,str) or len(description.strip())>10000:
        raise ValueError("Invalid description")
    identity=dict(name=name.strip(),description=description.strip())
    reviewed=None
    if review is not _UNCHANGED and review is not None:
        if not isinstance(review,dict) or set(review)!={"market","quick","sources"}:
            raise ValueError("Invalid reviewed quote")
        m,q=validate_valuation(review["market"],review["quick"],review["sources"])
        sources=[dict(url=s["url"],price=money(s["price"])/100,
                      title=str(s.get("title",""))[:300],admin_confirmed=True)
                 for s in review["sources"]]
        reviewed=dict(identity,market=m/100,quick=q/100,sources=sources,reviewed_by_admin=True,
                      review_id=str(uuid.uuid4()))
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,edit_revision FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return False
        check_edit_revision(expected_revision,row[2])
        if row[0]=="completed" or row[1] is not None or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        if reviewed is not None:
            # Explicitly save reviewed evidence, not inventory. Cancel an obsolete
            # search lease so its eventual result cannot replace this saved review.
            conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',
                note=NULL,search_payload=NULL,draft_payload=%s::jsonb,
                identity_payload=%s::jsonb,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
                (json.dumps(reviewed,ensure_ascii=False),json.dumps(identity,ensure_ascii=False),key))
        else:
            conn.execute("""UPDATE auto_parts_valuation_queue SET
                search_payload=CASE WHEN identity_payload->>'name'=%s THEN search_payload ELSE NULL END,
                draft_payload=CASE WHEN draft_payload->>'name'=%s
                    AND COALESCE(draft_payload->>'description','')=%s
                    AND NOT (%s AND COALESCE(draft_payload->>'reviewed_by_admin'='true',false))
                    THEN draft_payload ELSE NULL END,
                status='needs_review',note=NULL,
                identity_payload=%s::jsonb, edit_revision=edit_revision+1, updated_at=now() WHERE id=%s""",
                (identity["name"],identity["name"],identity["description"],review is None,json.dumps(identity,ensure_ascii=False),key))
    return dict(edit_revision=row[2]+1, **({"review_id":reviewed["review_id"]} if reviewed is not None else {}))

def begin_search(key, name, description, expected_revision=None):
    """Claim an immediate, private search. The claim expires after 120 seconds."""
    key=request_id(key)
    if not isinstance(name,str) or not 3<=len(name.strip())<=200:
        raise ValueError("Invalid name")
    if not isinstance(description,str) or len(description.strip())>10000:
        raise ValueError("Invalid description")
    identity=dict(name=name.strip(),description=description.strip())
    from datetime import datetime, timezone
    now=datetime.now(timezone.utc).timestamp()
    token=str(uuid.uuid4())
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,search_payload,edit_revision FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return None
        check_edit_revision(expected_revision,row[3])
        if row[0]=="completed" or row[1] is not None or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        prior=row[2] or {}
        if prior.get("state")=="evaluating" and prior.get("name")==identity["name"] and now-prior.get("started_at",0)<120:
            raise store.InventoryConflict("Search already running")
        claim=dict(state="evaluating",name=identity["name"],token=token,started_at=now,
                   search_id=str(uuid.uuid4()),queued_at=now,attempts=1)
        # A new search invalidates the previous quote even for the same name.
        # A manually identified draft must not be overwritten by a stale reserve worker.
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',note=NULL,
            draft_payload=NULL,
            identity_payload=%s::jsonb, search_payload=%s::jsonb,edit_revision=edit_revision+1,updated_at=now()
            WHERE id=%s""",(json.dumps(identity,ensure_ascii=False),json.dumps(claim),key))
    return token

def enqueue_search(key, name, description, expected_revision=None, with_revision=False):
    """Persist a private price job before acknowledging an HTTP request."""
    key=request_id(key)
    if not isinstance(name,str) or not 3<=len(name.strip())<=200:
        raise ValueError("Invalid name")
    if not isinstance(description,str) or len(description.strip())>10000:
        raise ValueError("Invalid description")
    identity=dict(name=name.strip(),description=description.strip())
    from datetime import datetime, timezone
    now=datetime.now(timezone.utc).timestamp()
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,search_payload,edit_revision FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return None
        check_edit_revision(expected_revision,row[3])
        if row[0]=="completed" or row[1] is not None or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        prior=row[2] or {}
        if prior.get("name")==identity["name"]:
            if prior.get("search_id") and prior.get("state") in ("queued","evaluating"):
                revision=conn.execute("""UPDATE auto_parts_valuation_queue SET
                    edit_revision=edit_revision+CASE WHEN identity_payload IS DISTINCT FROM %s::jsonb THEN 1 ELSE 0 END,
                    identity_payload=%s::jsonb WHERE id=%s RETURNING edit_revision""",
                    (json.dumps(identity,ensure_ascii=False),json.dumps(identity,ensure_ascii=False),key)).fetchone()[0]
                return (prior["search_id"],revision) if with_revision else prior["search_id"]
            if prior.get("state")=="evaluating" and now-prior.get("started_at",0)<120:
                raise store.InventoryConflict("Search already running")
        search_id=str(uuid.uuid4())
        payload=dict(state="queued",name=identity["name"],search_id=search_id,queued_at=now)
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',note=NULL,
            draft_payload=NULL,
            identity_payload=%s::jsonb,search_payload=%s::jsonb,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
            (json.dumps(identity,ensure_ascii=False),json.dumps(payload,ensure_ascii=False),key))
    return (search_id,row[3]+1) if with_revision else search_id

def claim_async_search():
    """Lease one queued or interrupted search, fenced against stale writes."""
    from datetime import datetime, timezone
    now=datetime.now(timezone.utc).timestamp()
    with store.connection() as conn:
        initialize(conn)
        while True:
            row=conn.execute("""SELECT id,search_payload FROM auto_parts_valuation_queue
                WHERE status='needs_review' AND rejected_at IS NULL
                  AND search_payload ? 'search_id'
                  AND ((search_payload->>'state'='queued' AND
                        COALESCE((search_payload->>'retry_after')::double precision,0) <= %s) OR
                    (search_payload->>'state'='evaluating' AND
                     (search_payload->>'started_at')::double precision <= %s))
                  AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory i WHERE i.id=auto_parts_valuation_queue.id)
                ORDER BY (search_payload->>'queued_at')::double precision ASC,id
                LIMIT 1 FOR UPDATE SKIP LOCKED""",(now,now-180)).fetchone()
            if not row: return None
            key,payload=row
            # A crash consumes an attempt too. Never reclaim a fourth lease
            # after repeated worker interruptions; fence the expired token.
            # Older interrupted synchronous claims did not record their first attempt.
            attempts=payload.get("attempts",1 if payload.get("state")=="evaluating" else 0)
            if attempts>=3:
                failed=dict(state="failed",name=payload["name"],
                    search_id=payload["search_id"],finished_at=now,attempts=attempts,
                    prices=[],candidates=[],notice="",
                    error="Paieška nutrūko po 3 bandymų. Bandykite dar kartą.")
                conn.execute("""UPDATE auto_parts_valuation_queue SET search_payload=%s::jsonb,
                    updated_at=now() WHERE id=%s""",(json.dumps(failed,ensure_ascii=False),key))
                continue
            token=str(uuid.uuid4())
            payload.pop("retry_after",None)
            payload.update(state="evaluating",token=token,started_at=now,
                           attempts=attempts+1)
            conn.execute("""UPDATE auto_parts_valuation_queue SET search_payload=%s::jsonb,
                updated_at=now() WHERE id=%s""",(json.dumps(payload,ensure_ascii=False),key))
            return str(key),payload["name"],token

def process_async_search(lookup):
    job=claim_async_search()
    if job is None: return False
    key,name,token=job
    try:
        status,result=lookup(name)
        if not isinstance(result,dict): raise ValueError("Invalid search result")
    except Exception:
        status,result=503,{"error":"Paieška laikinai nepasiekiama","prices":[],"candidates":[]}
    finish_search(key,token,status,result,retry_transient=True)
    return True

def finish_search(key, token, status, result, retry_transient=False):
    from datetime import datetime, timezone
    key=request_id(key)
    if not isinstance(token,str) or not token:
        return False
    with store.connection() as conn:
        row=conn.execute("""SELECT status,rejected_at,search_payload FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row or row[0]=="completed" or row[1] is not None:
            return False
        previous=row[2] or {}
        if previous.get("state")!="evaluating" or previous.get("token")!=token:
            return False
        if conn.execute("SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            return False
        # Treat malformed responses as transient upstream failures, not evidence.
        # A non-success response must never leave price candidates in a draft.
        if (type(status) is not int or not isinstance(result,dict) or
            (status==200 and (any(not isinstance(result.get(field,[]),list)
                or any(not isinstance(item,dict) for item in result.get(field,[]))
                for field in ("prices","candidates")) or
                any(not isinstance(result.get(field,""),str) for field in ("notice","error"))))):
            status,result=503,{"error":"Paieškos atsakymas netinkamas; kainos nepatvirtintos."}
        # Retry only temporary upstream failures of durable background jobs.
        # Preserve the private search ID; remove the lease before rescheduling.
        # The worker may restart, so both attempt count and deadline are durable.
        attempts=previous.get("attempts",1)
        if retry_transient and status==503 and attempts<3 and previous.get("search_id"):
            now=datetime.now(timezone.utc).timestamp()
            saved=dict(state="queued",name=previous["name"],search_id=previous["search_id"],
                       queued_at=previous.get("queued_at",now),attempts=attempts,
                       retry_after=now+30*attempts)
            conn.execute("""UPDATE auto_parts_valuation_queue SET search_payload=%s::jsonb,
                updated_at=now() WHERE id=%s""",(json.dumps(saved,ensure_ascii=False),key))
            return True
        saved=dict(state="needs_review" if status==200 else "failed",
            name=previous["name"],finished_at=datetime.now(timezone.utc).timestamp(),
            attempts=attempts,
            prices=result.get("prices",[])[:60] if status==200 else [],
            candidates=result.get("candidates",[])[:40] if status==200 else [],
            notice=result.get("notice","") if status==200 else "",
            error=(result.get("error","") if isinstance(result.get("error",""),str) else "")
                  or ("Paieška nepavyko. Bandykite dar kartą." if status!=200 else ""))
        if previous.get("search_id"):
            saved["search_id"]=previous["search_id"]
        conn.execute("""UPDATE auto_parts_valuation_queue SET search_payload=%s::jsonb,
            updated_at=now() WHERE id=%s""",(json.dumps(saved,ensure_ascii=False),key))
    return True

def reject(key, expected_revision=None):
    key=request_id(key)
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,edit_revision FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return False
        if row[0]=="completed" or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Approved item cannot be rejected")
        if row[1] is None:
            check_edit_revision(expected_revision,row[2])
            conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',
                rejected_at=now(),updated_at=now(),note=NULL,edit_revision=edit_revision+1 WHERE id=%s""",(key,))
    return True

def valuation(result):
    name=result.get("name")
    description=result.get("description")
    sources=result.get("sources")
    if not isinstance(name,str) or not 1<=len(name.strip())<=200:
        raise ValueError("Missing part identification")
    if not isinstance(description,str) or not 1<=len(description.strip())<=10000:
        raise ValueError("Missing description")
    if not isinstance(sources,list) or not 2<=len(sources)<=50:
        raise ValueError("At least two verified comparable listings required")
    keys=set()
    prices=[]
    verified=[]
    for source in sources:
        if not isinstance(source,dict): raise ValueError("Invalid source")
        url=source.get("url")
        if not isinstance(url,str) or len(url)>2048 or any(ord(c)<32 for c in url):
            raise ValueError("Invalid source URL")
        key=comparable_listing_key(url)
        if key in keys: raise ValueError("Duplicate comparable")
        keys.add(key)
        price=money(source.get("price"))
        if price<=0: raise ValueError("Invalid source price")
        if source.get("verified_by")!="chatgpt_original_listing":
            raise ValueError("Original listing must be checked")
        prices.append(price)
        verified.append(dict(url=url,price=price/100,
                             title=str(source.get("title",""))[:300],
                             verified_by="chatgpt_original_listing"))
    prices.sort()
    n=len(prices)
    market=(prices[(n-1)//2]+prices[n//2]+1)//2
    quick=(market*85+50)//100
    if quick<=0: raise ValueError("Invalid quick price")
    return dict(name=name.strip(),description=description.strip(),market=market/100,
                quick=quick/100,sources=verified,status="available")

def apply_one(result):
    key=request_id(result.get("id"))
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT photos,status FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row or row[1]!="pending": return False
        photos=row[0]
        if conn.execute("SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            conn.execute("UPDATE auto_parts_valuation_queue SET status='completed',updated_at=now() WHERE id=%s",(key,))
            return True
        if result.get("status")=="needs_review":
            note=result.get("note")
            if not isinstance(note,str) or not note.strip() or len(note)>500: raise ValueError("Invalid review note")
            conn.execute("UPDATE auto_parts_valuation_queue SET status='needs_review',note=%s,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s",(note,key))
            return True
        if result.get("status")!="completed": raise ValueError("Invalid result status")
        payload=valuation(result)
        # A worker may NEVER approve an item, expose its photos or create
        # publication jobs. Only the authenticated explicit inventory POST can.
        payload.pop("status",None)
        # Fence reserve results just like a fresh search or manually reviewed quote.
        payload["review_id"]=str(uuid.uuid4())
        conn.execute("""UPDATE auto_parts_valuation_queue
            SET status='needs_review',draft_payload=%s::jsonb,note=NULL,edit_revision=edit_revision+1,updated_at=now()
            WHERE id=%s""",(json.dumps(payload,ensure_ascii=False),key))
        return True

def apply_worker_results():
    raw=os.environ.get("AUTO_PARTS_WORKER_RESULTS")
    if not raw:
        export_pending_for_authorized_worker()
        return
    try:
        results=json.loads(raw)
        if not isinstance(results,list) or len(results)>20: raise ValueError("Invalid batch")
    except (ValueError,TypeError):
        print("Valuation worker: invalid result batch",flush=True)
        return
    for result in results:
        try:
            if not isinstance(result,dict): raise ValueError("Invalid result")
            if apply_one(result):
                print('Valuation worker result applied:',request_id(result.get('id')),flush=True)
        except Exception as exc:
            # Do not log data, credentials or listing contents. Pending jobs survive.
            print("Valuation worker result rejected:",type(exc).__name__,flush=True)
    export_pending_for_authorized_worker()


def export_pending_for_authorized_worker():
    """Opt-in encrypted export through authorized private Render logs.
    Never log plaintext photos or credentials.
    """
    raw_key = os.environ.get("AUTO_PARTS_WORKER_EXPORT_KEY", "")
    if not re.fullmatch(r"[a-f0-9]{64}", raw_key):
        return
    try:
        from hashlib import sha256
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        key = bytes.fromhex(raw_key)
        tag = sha256(key).hexdigest()[:16]
        with store.connection() as conn:
            initialize(conn)
            row = conn.execute("""SELECT q.id,q.previews FROM auto_parts_valuation_queue q
                LEFT JOIN auto_parts_inventory i ON i.id=q.id
                WHERE q.status='pending' AND i.id IS NULL
                ORDER BY q.created_at ASC LIMIT 1""").fetchone()
        payload = {"id":str(row[0]),"previews":row[1]} if row else {"id":None,"previews":[]}
        encoded = json.dumps(payload,separators=(",",":")).encode("ascii")
        nonce = os.urandom(12)
        sealed = base64.b64encode(nonce + ChaCha20Poly1305(key).encrypt(nonce,encoded,b"TAZERIS-AUTO-PARTS-EXPORT-v1")).decode("ascii")
        chunks = [sealed[i:i+1800] for i in range(0,len(sealed),1800)]
        batch = nonce.hex()
        for i,chunk in enumerate(chunks):
            print(f"AP_WORKER_EXPORT_V1 {tag} {batch} {i+1}/{len(chunks)} {chunk}",flush=True)
    except Exception as exc:
        print("Auto Parts encrypted worker export failed:", type(exc).__name__,flush=True)
