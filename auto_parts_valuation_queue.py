"""Durable private valuation queue. Worker results arrive through the authorized
Render environment connector, never a public endpoint or a public GitHub commit."""
import os, json, uuid, base64, re
from io import BytesIO
from PIL import Image, ImageOps
import auto_parts_storage as store
from auto_parts_domain import money, comparable_listing_key

def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_valuation_queue (
        id uuid PRIMARY KEY, photos jsonb NOT NULL, previews jsonb NOT NULL,
        status text NOT NULL DEFAULT 'pending', note text,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CHECK(status IN ('pending','completed','needs_review')))""")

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

def enqueue(key, photos):
    key=request_id(key)
    with store.connection() as conn:
        initialize(conn)
        existing=conn.execute("SELECT photos,status FROM auto_parts_valuation_queue WHERE id=%s",(key,)).fetchone()
        if existing:
            if existing[0]!=photos: raise store.InventoryConflict("Different photos for same request")
            return existing[1]
    previews=[]
    for path in photos:
        photo=store.get_image(path.rsplit("/",1)[1])
        if photo is None: raise ValueError("Missing photo")
        previews.append(preview(photo[1]))
    with store.connection() as conn:
        initialize(conn)
        conn.execute("""INSERT INTO auto_parts_valuation_queue(id,photos,previews)
            VALUES (%s,%s::jsonb,%s::jsonb) ON CONFLICT(id) DO NOTHING""",
            (key,json.dumps(photos),json.dumps(previews)))
        row=conn.execute("SELECT photos,status FROM auto_parts_valuation_queue WHERE id=%s",(key,)).fetchone()
        if row[0]!=photos: raise store.InventoryConflict("Different photos for same request")
        return row[1]

def list_requests():
    with store.connection() as conn:
        initialize(conn)
        rows=conn.execute("""WITH jobs AS (
            SELECT q.id,CASE WHEN i.id IS NOT NULL THEN 'completed' ELSE q.status END AS status,
                q.note,q.photos,q.created_at,q.updated_at
            FROM auto_parts_valuation_queue q LEFT JOIN auto_parts_inventory i ON i.id=q.id
        ), ranked AS (
            SELECT *,ROW_NUMBER() OVER (PARTITION BY status ORDER BY
                CASE WHEN status='pending' THEN created_at END ASC,
                updated_at DESC,id ASC) AS position
            FROM jobs
        )
        SELECT id,status,note,photos,created_at FROM ranked WHERE position<=50
        ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'needs_review' THEN 1 ELSE 2 END,position""").fetchall()
        return [dict(id=str(k),status=s,note=n,photo=p[0],photos=p,created_at=t.isoformat())
                for k,s,n,p,t in rows]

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
            conn.execute("UPDATE auto_parts_valuation_queue SET status='needs_review',note=%s,updated_at=now() WHERE id=%s",(note,key))
            return True
        if result.get("status")!="completed": raise ValueError("Invalid result status")
        payload=valuation(result)
        payload.update(photo=photos[0],photos=photos)
        inserted=conn.execute("""INSERT INTO auto_parts_inventory(id,payload)
            VALUES (%s,%s::jsonb) ON CONFLICT(id) DO NOTHING RETURNING id""",
            (key,json.dumps(payload,ensure_ascii=False))).fetchone()
        if inserted:
            import auto_parts_publication as publication
            for platform in publication.PLATFORMS:
                publication.record_blocked(conn,key,platform,"publish",money(payload["quick"]))
        conn.execute("UPDATE auto_parts_valuation_queue SET status='completed',updated_at=now() WHERE id=%s",(key,))
        return True

def _apply_worker_results():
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
            apply_one(result)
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

def export_pending_for_worker():
    """Explicit, encrypted, one-batch export via the owner-only Render log connector.

    No public endpoint, no plaintext images or credentials in logs, and no DB
    network access changes. An ephemeral key must be supplied by the worker.
    """
    key_hex=os.environ.get('AUTO_PARTS_WORKER_EXPORT_KEY','')
    marker=os.environ.get('AUTO_PARTS_WORKER_EXPORT_ID','')
    if not key_hex or not marker:
        return
    if not re.fullmatch(r'[0-9a-f]{64}',key_hex) or not re.fullmatch(r'[0-9a-z]{12,32}',marker):
        print('Auto Parts worker export: invalid configuration',flush=True)
        return
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    cipher=ChaCha20Poly1305(bytes.fromhex(key_hex))
    try:
        with store.connection() as conn:
            initialize(conn)
            row=conn.execute('''SELECT id,previews FROM auto_parts_valuation_queue
                WHERE status='pending' ORDER BY created_at,id LIMIT 1''').fetchone()
        if row is None:
            print('APEXPORT '+marker+' EMPTY',flush=True)
            return
        job,previews=row
        if not isinstance(previews,list) or not 1<=len(previews)<=6:
            raise ValueError('Invalid preview gallery')
        batch=uuid.uuid4().hex[:12]
        for i,jpeg in enumerate(previews):
            if not isinstance(jpeg,str) or len(jpeg)>60000:
                raise ValueError('Invalid preview')
            payload=json.dumps(dict(id=str(job),index=i,count=len(previews),jpeg=jpeg),separators=(',',':')).encode('utf-8')
            nonce=os.urandom(12)
            encrypted=base64.b64encode(nonce+cipher.encrypt(nonce,payload,b'auto-parts-export-v1')).decode('ascii')
            parts=[encrypted[k:k+3000] for k in range(0,len(encrypted),3000)]
            for k,part in enumerate(parts):
                print(f'APEXPORT {marker} {batch} {i} {k} {len(parts)} {part}',flush=True)
        print(f'APEXPORT {marker} {batch} COMPLETE {len(previews)}',flush=True)
    except Exception as exc:
        print('Auto Parts worker export failed: '+type(exc).__name__,flush=True)


def apply_worker_results():
    _apply_worker_results()
    export_pending_for_worker()
