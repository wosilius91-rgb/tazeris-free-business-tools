"""Durable private valuation queue. Worker results arrive through the authorized
Render environment connector, never a public endpoint or a public GitHub commit."""
import os, json, uuid, base64, re, logging
from io import BytesIO
from PIL import Image, ImageOps
import auto_parts_storage as store
from auto_parts_domain import money, comparable_listing_key, validate_valuation, quick_sale_cents

_UNCHANGED = object()
_LEASE_SECONDS = 180


def _lease_live(payload, now):
    started=payload.get("started_at")
    return type(started) in (int,float) and started > now-_LEASE_SECONDS

def initialize(conn):
    columns = ("draft_payload", "rejected_at", "identity_payload", "search_payload", "label_payload", "edit_revision", "recognition_payload", "upload_intent")
    def complete():
        return conn.execute("""SELECT count(*) FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='auto_parts_valuation_queue'
            AND column_name=ANY(%s)""", (list(columns),)).fetchone()[0] == len(columns)
    if complete(): return
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('autovalta-valuation-schema-v2',0))")
    if complete(): return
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
    for column, kind in (("rejected_at", "timestamptz"), ("identity_payload", "jsonb"), ("search_payload", "jsonb"), ("label_payload", "jsonb"), ("edit_revision", "bigint NOT NULL DEFAULT 0"), ("recognition_payload", "jsonb"), ("upload_intent", "jsonb")):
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
        # Drop all inherited metadata before encoding the reduced private copy.
        # EXIF orientation has already been applied; the original is untouched.
        image.info.clear()
        for size in (768,600,480,360):
            image.thumbnail((size,size))
            # Preserve the small model/OEM markings whenever the fixed byte
            # budget allows. Prefer spatial detail before shrinking the copy.
            for quality in (90,80,70,60,50):
                out=BytesIO()
                image.save(out,"JPEG",quality=quality,optimize=True)
                if out.tell()<=45000:
                    return base64.b64encode(out.getvalue()).decode("ascii")
    raise ValueError("Preview too large")

def new_recognition(hint=""):
    import time
    return dict(state="pending",job_id=str(uuid.uuid4()),attempts=0,queued_at=time.time(),hint=hint)

def enqueue_recognition(key, expected_revision):
    """Explicit retry; a repeated click cannot start duplicate provider calls."""
    key=request_id(key)
    if type(expected_revision) is not int or expected_revision<0: raise ValueError("Missing draft revision")
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,edit_revision,identity_payload,recognition_payload,search_payload,draft_payload,upload_intent
            FROM auto_parts_valuation_queue WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return None
        check_edit_revision(expected_revision,row[2])
        if row[0]=="completed" or row[1] is not None or conn.execute(
                "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        previous=row[4] or {}
        if row[5] is None and previous.get("state") in ("pending","running"):
            return dict(recognition={k:v for k,v in previous.items() if k not in ("token","prior_draft")},edit_revision=row[2])
        hint=(row[3] or {}).get("name","")
        # A previous model prediction is not an owner-supplied hint. Retrying
        # must not anchor the provider to its own earlier guess (including
        # legacy retries). Only the immutable original upload hint is known
        # to be owner-supplied here. An explicit identity edit clears the
        # recognition payload and remains a valid new owner hint.
        if previous and isinstance(row[6],dict) and row[6].get("recognition_generated") is True:
            hint=(row[7] or {}).get("hint","")
        payload=new_recognition(hint)
        # A retry is not consent to lose the owner's saved description, quote
        # or acquisition fields if the provider is unavailable. Keep a private
        # recovery copy while the active draft is fenced against approval.
        if isinstance(row[6],dict):
            payload["prior_draft"]=row[6]
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='pending',note=NULL,
            recognition_payload=%s::jsonb,search_payload=NULL,draft_payload=NULL,
            edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",(json.dumps(payload),key))
        return dict(recognition={k:v for k,v in payload.items() if k!="prior_draft"},edit_revision=row[2]+1)

def claim_recognition(target_id=None):
    """Lease one photo recognition, including untouched legacy pending uploads."""
    import time
    if target_id is not None: target_id=request_id(target_id)
    now=time.time()
    with store.connection() as conn:
        initialize(conn)
        # Older hinted uploads accidentally queued both jobs. The owner-supplied
        # identity takes precedence; never send those photos to the AI provider
        # or replace their manual price search. Fence even already leased legacy
        # jobs; never touch inventory or completed/rejected drafts.
        conn.execute("""UPDATE auto_parts_valuation_queue q SET recognition_payload=NULL,updated_at=now()
            WHERE q.status='needs_review' AND q.rejected_at IS NULL
              AND q.search_payload IS NOT NULL AND q.recognition_payload IS NOT NULL
              AND (%s::uuid IS NULL OR q.id=%s::uuid)
              AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory i WHERE i.id=q.id)""",(target_id,target_id))
        while True:
            row=conn.execute("""SELECT id,photos,previews,identity_payload,recognition_payload,edit_revision
                FROM auto_parts_valuation_queue q
                WHERE rejected_at IS NULL AND status<>'completed' AND draft_payload IS NULL
                AND search_payload IS NULL
                AND (%s::uuid IS NULL OR q.id=%s::uuid)
                AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory i WHERE i.id=q.id)
                AND ((recognition_payload IS NULL AND status='pending' AND edit_revision=0)
                  OR (recognition_payload->>'state'='pending' AND
                      COALESCE((recognition_payload->>'retry_after')::double precision,0)<=%s)
                  OR (recognition_payload->>'state'='running' AND
                      (recognition_payload->>'started_at')::double precision<=%s))
                ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""",(target_id,target_id,now,now-_LEASE_SECONDS)).fetchone()
            if not row: return None
            key,photos,previews,identity,payload,revision=row
            payload=payload or new_recognition((identity or {}).get("name",""))
            if payload.get("attempts",0)>=3:
                payload={k:v for k,v in payload.items() if k not in ("token","retry_after")}
                payload.update(state="error",error="Atpažinimas nutrūko po 3 bandymų. Galite pakartoti.",finished_at=now)
                prior=payload.pop("prior_draft",None)
                if isinstance(prior,dict):
                    payload["restored_draft"]=True
                conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',recognition_payload=%s::jsonb,
                    draft_payload=%s::jsonb,note=%s,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
                    (json.dumps(payload,ensure_ascii=False),json.dumps(prior,ensure_ascii=False) if isinstance(prior,dict) else None,
                     payload["error"],key))
                continue
            token=str(uuid.uuid4())
            payload={k:v for k,v in payload.items() if k not in ("retry_after","error","finished_at")}
            payload.update(state="running",token=token,started_at=now,
                           attempts=payload.get("attempts",0)+1,edit_revision=revision)
            conn.execute("""UPDATE auto_parts_valuation_queue SET status='pending',note=NULL,
                recognition_payload=%s::jsonb,search_payload=NULL,updated_at=now() WHERE id=%s""",(json.dumps(payload),key))
            return dict(id=str(key),token=token,photos=photos,previews=previews,
                        hint=payload.get("hint",""),edit_revision=revision)

def recognition_claim_current(claim):
    """Check that the owner still permits this leased private recognition."""
    if not isinstance(claim,dict):
        return False
    try:
        key=request_id(claim.get("id"))
    except ValueError:
        return False
    token=claim.get("token")
    revision=claim.get("edit_revision")
    if not isinstance(token,str) or not token or type(revision) is not int:
        return False
    import time
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT (q.recognition_payload->>'started_at')::double precision
            FROM auto_parts_valuation_queue q
            WHERE q.id=%s AND q.status='pending' AND q.rejected_at IS NULL
              AND q.draft_payload IS NULL AND q.search_payload IS NULL
              AND q.edit_revision=%s AND q.recognition_payload->>'state'='running'
              AND q.recognition_payload->>'token'=%s
              AND q.recognition_payload->>'edit_revision'=%s
              AND (q.recognition_payload->>'started_at')::double precision > %s
              AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory i WHERE i.id=q.id)""",
            (key,revision,token,str(revision),time.time()-_LEASE_SECONDS)).fetchone()
        # The database round-trip itself may have crossed the lease deadline.
        return row is not None and _lease_live({"started_at":row[0]},time.time())

def recognition_draft(result):
    """Keep identification even when actual comparable prices could not be found."""
    from auto_parts_market import _url, car_pricing_blocker, lithuanian_offer_url, validated_local_offer_evidence
    from datetime import datetime, timezone
    if not isinstance(result,dict): raise ValueError("Invalid recognition result")
    name=result.get("name")
    description=result.get("description")
    if not isinstance(name,str) or not 1<=len(name.strip())<=200: raise ValueError("Missing identification")
    if not isinstance(description,str) or not 1<=len(description.strip())<=10000: raise ValueError("Missing description")
    raw_sources=result.get("sources",[])
    if not isinstance(raw_sources,list) or len(raw_sources)>50: raise ValueError("Invalid sources")
    sources_by_key={}
    conflicting_keys=set()
    rejected_page_keys=set()
    stale_evidence=False
    observed_now=datetime.now(timezone.utc)
    for source in raw_sources:
        if not isinstance(source,dict): continue
        url=source.get("url","")
        if not isinstance(url,str) or len(url)>2048 or any(ord(c)<32 for c in url): continue
        try:
            url=_url(url)
            # Even unverified navigation leads must stay within the requested
            # Lithuanian market; an upstream result cannot widen that scope.
            if not lithuanian_offer_url(url):
                continue
            key=comparable_listing_key(url)
            entry={"url":url,"title":str(source.get("title",""))[:300]}
            evidence=validated_local_offer_evidence(source)
            if evidence is not None:
                # A new instant valuation must use observations from this run,
                # not replayed historic quotes or future-dated evidence. Allow
                # a small clock skew and a generous window for queued processing.
                age=(observed_now-datetime.fromisoformat(evidence["observed_at"])).total_seconds()
                if not -60<=age<=900:
                    stale_evidence=True
                    evidence=None
            previous=sources_by_key.get(key)
            if evidence is not None:
                if previous and previous.get("verified") is True:
                    if (money(previous["price"])!=money(evidence["price"])
                            or previous["condition"]!=evidence["condition"]
                            or " ".join(previous["title"].casefold().split())!=" ".join(evidence["title"].casefold().split())):
                        conflicting_keys.add(key)
                    continue
                entry=evidence
            else:
                # An original-page observation that failed validation is not
                # merely a search excerpt. Do not hide it behind an older
                # verified alias of the same listing.
                if source.get("source")=="product_page":
                    rejected_page_keys.add(key)
                if previous is not None:
                    continue
            sources_by_key[key]=entry
        except (ValueError,TypeError): continue
    # Aliases, tracking parameters and different display languages are not
    # independent observations. Conflicting snapshots must not price a draft.
    conflicting_keys.update(key for key in rejected_page_keys
                            if sources_by_key.get(key,{}).get("verified") is True)
    sources=[{"url":source["url"],"title":source["title"]} if key in conflicting_keys else source
             for key,source in sources_by_key.items()]
    verified=[source for source in sources if source.get("verified") is True]
    local_prices=sorted(money(source["price"]) for source in verified)
    mixed_conditions=len({source["condition"] for source in verified})>1
    # Recheck the market module's safety constraints at the persistence boundary.
    # An inconsistent intermediate result must not become a priced private draft.
    target_condition=result.get("condition")
    wanted={"new":"new","used":"used","used_unknown":"used"}.get(target_condition) if isinstance(target_condition,str) else None
    # The current recognizer always supplies condition. Missing metadata
    # must not silently bypass this persistence-boundary check.
    wrong_condition=(wanted is None or any(source["condition"]!=wanted for source in verified))
    excessive_spread=bool(local_prices and local_prices[-1]*2>local_prices[0]*5)
    # The provider maps low/medium/high confidence to 0.2/0.6/0.9.
    # Keep identification and evidence, but do not price a low-confidence
    # or explicitly malformed identification even if a stale quote is attached.
    confidence=result.get("confidence")
    uncertain_identity=(type(confidence) not in (int,float) or not 0.5<=confidence<=1)
    market=quick=None
    proposed_price=result.get("market") is not None
    car_blocker=car_pricing_blocker(result) if proposed_price else ""
    invalid_median=False
    if (proposed_price and result.get("pricing_state") in ("ready","priced")
            and local_prices and not conflicting_keys and not mixed_conditions and not car_blocker
            and not wrong_condition and not excessive_spread and not uncertain_identity and not stale_evidence):
        if isinstance(result["market"],bool): raise ValueError("Invalid market price")
        cents=money(result["market"])
        n=len(local_prices)
        local_median=(local_prices[(n-1)//2]+local_prices[n//2]+1)//2
        if cents>0 and cents==local_median:
            market=cents/100
            quick=quick_sale_cents(cents)/100
        else:
            invalid_median=True
    notice=result.get("notice","")
    if not isinstance(notice,str): notice=""
    if car_blocker:
        notice=car_blocker
    elif conflicting_keys:
        notice="To paties skelbimo duomenys prieštarauja vieni kitiems. Kaina nepatvirtinta; patikrinkite šaltinį."
    elif stale_evidence:
        notice="Pasiūlymų patikrinimo laikas pasenęs arba netinkamas. Kaina nepatvirtinta; pakartokite paiešką."
    elif mixed_conditions:
        notice="Palyginimuose sumaišytos skirtingos prekių būklės. Kaina nepatvirtinta; patikslinkite būklę."
    elif wrong_condition and verified:
        notice="Pasiūlymų būklė neatitinka vertinamos prekės arba jos būklė nepatvirtinta. Kaina nepatvirtinta."
    elif excessive_spread:
        notice="Patikrintų pasiūlymų kainos labai skiriasi. Kaina nepatvirtinta; patikslinkite komplektaciją ir būklę."
    elif uncertain_identity and proposed_price:
        notice="Daikto atpažinimas nepakankamai patikimas. Kaina nepatvirtinta; patikslinkite modelį arba etiketę."
    elif invalid_median:
        notice="Siūloma kaina neatitinka patikrintų pasiūlymų medianos. Kaina nepatvirtinta; pakartokite paiešką."
    elif proposed_price and market is None:
        notice="Nepakanka patikimų kainos įrodymų arba vertinimas nebaigtas. Kaina nepatvirtinta; patikrinkite pasiūlymus."
    if type(confidence) not in (int,float) or not 0<=confidence<=1: confidence=None
    count=sum(source.get("verified") is True for source in sources)
    preliminary=market is not None and count==1
    if preliminary and "preliminar" not in notice.lower():
        notice="Preliminari kaina pagal vieną tikslų aktyvų pasiūlymą. "+notice
    return dict(name=name.strip(),description=description.strip(),market=market,quick=quick,
                pricing_state="priced" if market is not None else "needs_price",sources=sources,
                preliminary=preliminary,comparable_count=count,
                kind="car" if result.get("kind")=="car" else "part",confidence=confidence,
                notice=notice[:1000],review_id=str(uuid.uuid4()),recognition_generated=True)

def finish_recognition(key, token, result=None, *, error=None, retryable=False):
    import time
    key=request_id(key)
    draft=recognition_draft(result) if error is None else None
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,recognition_payload,edit_revision,search_payload,identity_payload
            FROM auto_parts_valuation_queue WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return False
        state=row[2] or {}
        # Sample after the row lock: a concurrent edit may have delayed us
        # past the lease deadline while the transaction was waiting.
        now=time.time()
        if (row[0]=="completed" or row[1] is not None or row[4] is not None or state.get("state")!="running"
                or not isinstance(token,str) or not token or state.get("token")!=token
                or not _lease_live(state,now)
                or state.get("edit_revision")!=row[3] or conn.execute(
                    "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone()):
            return False
        # The inventory query may itself have crossed the lease deadline.
        now=time.time()
        if not _lease_live(state,now):
            return False
        saved={k:v for k,v in state.items() if k not in ("token","started_at","retry_after","edit_revision")}
        if error is not None:
            message=error if isinstance(error,str) and 0<len(error)<=500 else "Atpažinti nepavyko. Galite pakartoti."
            if retryable and saved.get("attempts",0)<3:
                saved.update(state="pending",retry_after=now+5*saved["attempts"],error=message)
                conn.execute("""UPDATE auto_parts_valuation_queue SET recognition_payload=%s::jsonb,
                    note=%s,updated_at=now() WHERE id=%s""",(json.dumps(saved,ensure_ascii=False),message,key))
            else:
                saved.update(state="error",error=message,finished_at=now)
                prior=saved.pop("prior_draft",None)
                if isinstance(prior,dict):
                    saved["restored_draft"]=True
                conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',recognition_payload=%s::jsonb,
                    draft_payload=%s::jsonb,note=%s,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
                    (json.dumps(saved,ensure_ascii=False),json.dumps(prior,ensure_ascii=False) if isinstance(prior,dict) else None,
                     message,key))
            return True
        prior=saved.pop("prior_draft",None)
        # The vision provider never determines a real acquisition cost.
        # The most recent saved owner facts may be in the private identity
        # after a manual search invalidated the previous price.
        acquisition=_saved_acquisition(prior,row[5])
        for field in ("purchase_cost_cents","purchased_on","initial_expense"):
            if field in acquisition:
                draft[field]=acquisition[field]
        # A saved owner category is a factual input, not a model prediction.
        # If recognition disagrees, retain the owner's category and require
        # review rather than attaching a quote for a potentially different item.
        owner_category=(isinstance(prior,dict) and (prior.get("owner_prepared") is True
                        or prior.get("owner_category_preserved") is True)
                        or isinstance(row[5],dict) and row[5].get("kind") in ("car","part"))
        if owner_category and acquisition.get("kind") in ("car","part"):
            # Retain provenance across any number of recognition retries. This
            # is not owner approval of the provider's proposed name or price.
            draft["owner_category_preserved"]=True
            if draft["kind"]!=acquisition["kind"]:
                draft.update(kind=acquisition["kind"],market=None,quick=None,
                             pricing_state="needs_price",preliminary=False,
                             sources=[],comparable_count=0,
                             notice="Atpažinta kategorija nesutampa su išsaugota. Patikrinkite prekę ir kainas.")
        saved.update(state="ready",pricing_state=draft["pricing_state"],finished_at=now)
        saved.pop("error",None)
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',note=NULL,
            draft_payload=%s::jsonb,identity_payload=%s::jsonb,recognition_payload=%s::jsonb,
            search_payload=NULL,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
            (json.dumps(draft,ensure_ascii=False),json.dumps({k:draft[k] for k in ("name","description")},ensure_ascii=False),
             json.dumps(saved,ensure_ascii=False),key))
    # Emit only a fixed status after the private draft transaction has committed.
    # This is not a publication event, and contains no identifying item data.
    logging.warning("AUTOVALTA recognition private draft committed: %s",
                    "priced" if draft["pricing_state"]=="priced" else "needs_price")
    return True

def process_recognition(recognise):
    claim=claim_recognition()
    if claim is None: return False
    if not recognition_claim_current(claim):
        return True
    try:
        result=recognise(claim)
        finish_recognition(claim["id"],claim["token"],result)
    except Exception as exc:
        # Provider exception text can contain credentials or request bodies.
        message=getattr(exc,"user_message",None) or "Nuotraukos atpažinimas šiuo metu nepavyko. Galite pakartoti."
        finish_recognition(claim["id"],claim["token"],error=message,retryable=getattr(exc,"retryable",False) is True)
    return True

def enqueue_details(key, photos, hint="", *, mode=None, radar_id=None):
    """Atomically queue the owner's chosen recognition or manual search.

    An explicit mode is independent of the optional recognition hint. Older
    clients which omit mode retain their historical hint-to-search behavior.
    Explicit retries bind the original mode and hint as well as photographs;
    they cannot silently restart or reinterpret an existing draft.
    """
    key=request_id(key)
    if mode not in (None,"recognition","search","manual_car","private_photo"):
        raise ValueError("Invalid upload mode")
    if not isinstance(hint,str) or len(hint.strip())>200:
        raise ValueError("Invalid name")
    hint=hint.strip()
    manual_car=mode=="manual_car"
    # Explicit private capture without consent to contact a vision/search provider.
    private_photo=mode=="private_photo"
    private_note="Nuotraukos išsaugotos privačiai be automatinio atpažinimo. Įrašykite tikslų modelį arba OEM kodą." if private_photo else None
    manual=mode=="search" or (mode is None and bool(hint))
    if (manual or manual_car) and len(hint)<3:
        raise ValueError("Manual search requires at least three name or model characters")
    intent={"mode":mode,"hint":hint} if mode is not None else None
    if radar_id is not None:
        radar_id=request_id(radar_id)
        if not manual_car or radar_id!=key:
            raise ValueError("Radaro automobilio registracijai reikalingas tas pats skelbimo ID.")
        intent["radar_id"]=radar_id
    identity={"name":hint,"description":""} if hint else None
    if manual_car:
        identity["kind"]="car"
    search=None
    if manual:
        from datetime import datetime, timezone
        search=dict(state="queued",name=hint,search_id=str(uuid.uuid4()),
                    queued_at=datetime.now(timezone.utc).timestamp())
    query="""SELECT photos,CASE WHEN rejected_at IS NOT NULL THEN 'rejected'
        WHEN status='needs_review' AND draft_payload IS NOT NULL THEN 'ready'
        ELSE status END,identity_payload,search_payload - 'token',label_payload,draft_payload,edit_revision,recognition_payload - 'token' - 'prior_draft',upload_intent,note
        FROM auto_parts_valuation_queue WHERE id=%s"""
    def response(row):
        if row[0]!=photos: raise store.InventoryConflict("Different photos for same request")
        if row[8]!=intent:
            raise store.InventoryConflict("This upload already has a different action or hint")
        result=dict(status=row[1],edit_revision=row[6])
        if intent is not None:
            result["mode"]=intent["mode"]
            if intent.get("radar_id"): result["radar_id"]=intent["radar_id"]
        if row[1] not in ("completed","rejected"):
            if private_photo and row[9]: result["note"]=row[9]
            if row[7] is not None: result["recognition"]=row[7]
            if row[2] is not None: result["identity"]=row[2]
            if row[3] is not None: result["search"]=row[3]
            if row[4] is not None: result["labels"]=row[4]
            if row[1]=="ready" and row[5] is not None: result["draft"]=row[5]
        return result
    with store.connection() as conn:
        initialize(conn)
        existing=conn.execute(query,(key,)).fetchone()
        if existing: return response(existing)
        if radar_id is not None:
            import auto_parts_radar as radar
            radar.initialize(conn)
            row=conn.execute("SELECT status FROM auto_parts_radar_items WHERE id=%s",(radar_id,)).fetchone()
            if not row or row[0] in ("sold","dismissed"):
                raise ValueError("Radaro skelbimas nebegalioja. Atnaujinkite radarą.")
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
        if radar_id is not None:
            # Keep source validation and insertion atomic. Existing retries are
            # allowed even if the original listing was subsequently archived.
            import auto_parts_radar as radar
            radar.initialize(conn)
            source=conn.execute("SELECT status FROM auto_parts_radar_items WHERE id=%s FOR SHARE",(radar_id,)).fetchone()
            existing=conn.execute(query,(key,)).fetchone()
            if existing: return response(existing)
            if not source or source[0] in ("sold","dismissed"):
                raise ValueError("Radaro skelbimas nebegalioja. Atnaujinkite radarą.")
        store.lock_image_references(conn, photos)
        conn.execute("""INSERT INTO auto_parts_valuation_queue
            (id,photos,previews,status,identity_payload,search_payload,label_payload,recognition_payload,upload_intent,note)
            VALUES (%s,%s::jsonb,%s::jsonb,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s)
            ON CONFLICT(id) DO NOTHING""",
            (key,json.dumps(photos),json.dumps(previews),
             "needs_review" if manual or manual_car or private_photo else "pending",
             json.dumps(identity,ensure_ascii=False) if identity else None,
             json.dumps(search,ensure_ascii=False) if search else None,
             json.dumps(labels,ensure_ascii=False) if labels is not None else None,
             json.dumps(new_recognition(hint)) if not (manual or manual_car or private_photo) else None,
             json.dumps(intent,ensure_ascii=False) if intent is not None else None,private_note))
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
                CASE WHEN i.id IS NULL AND q.rejected_at IS NULL THEN q.label_payload ELSE NULL END AS labels,
                CASE WHEN i.id IS NULL AND q.rejected_at IS NULL THEN q.recognition_payload - 'token' - 'prior_draft' ELSE NULL END AS recognition,
                q.upload_intent->>'radar_id' AS radar_id
            FROM auto_parts_valuation_queue q LEFT JOIN auto_parts_inventory i ON i.id=q.id
        ), ranked AS (
            SELECT *,ROW_NUMBER() OVER (PARTITION BY status ORDER BY
                CASE WHEN status='pending' THEN created_at END ASC,
                updated_at DESC,id ASC) AS position
            FROM jobs
        )
        SELECT id,status,note,photos,created_at,draft,identity,search,labels,edit_revision,recognition,radar_id FROM ranked
        WHERE position<=50 OR id=%s::uuid
        ORDER BY CASE status WHEN 'ready' THEN 0 WHEN 'needs_review' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END,position""",(focus,)).fetchall()
        return [dict(id=str(k),status=s,note=n,photo=p[0],photos=p,created_at=t.isoformat(),draft=d,identity=identity,search=search,labels=labels,edit_revision=revision,recognition=recognition,radar_id=radar_id)
                for k,s,n,p,t,d,identity,search,labels,revision,recognition,radar_id in rows]

def check_edit_revision(expected, actual):
    # Older clients omit the optional fence; current browser always sends it.
    if expected is not None:
        if type(expected) is not int or expected < 0:
            raise ValueError("Invalid draft revision")
        if expected != actual:
            raise store.InventoryConflict("Juodraštis pakeistas kitame lange. Atverkite naujausią juodraštį iš sąrašo.")

def _saved_acquisition(draft, identity, recognition=None):
    """Keep factual owner inputs when a quote is invalidated, not the quote."""
    prior=(recognition or {}).get("prior_draft")
    for value in (draft, prior, identity):
        if isinstance(value,dict) and "kind" in value:
            return {field:value[field] for field in ("kind","purchase_cost_cents","purchased_on","initial_expense") if field in value}
    return {}


def save_draft(key, data):
    """Save the owner's editable proposal; this never approves inventory."""
    key=request_id(key)
    fields={"name","description","market","quick","edit_revision"}
    cost_keys={"kind","purchase_cost","purchased_on"}
    if not isinstance(data,dict) or not fields.issubset(data) or set(data)-fields-cost_keys-{"sources","initial_expense"}:
        raise ValueError("Invalid draft fields")
    name,description=data["name"],data["description"]
    if not isinstance(name,str) or not 1<=len(name.strip())<=200: raise ValueError("Invalid name")
    if not isinstance(description,str) or len(description.strip())>10000: raise ValueError("Invalid description")
    if type(data["edit_revision"]) is not int or data["edit_revision"]<0: raise ValueError("Missing draft revision")
    amounts={}
    for field in ("market","quick"):
        value=data[field]
        if value is None: amounts[field]=None
        else:
            if isinstance(value,bool): raise ValueError("Invalid price")
            cents=money(value)
            if cents<=0: raise ValueError("Positive price required")
            amounts[field]=cents/100
    if amounts["market"] is not None and amounts["quick"] is not None and amounts["quick"]>amounts["market"]:
        raise ValueError("Quick price exceeds market price")
    # Manual comparables are evidence only when the owner explicitly checked
    # every listing and the submitted prices match their calculated quote.
    reviewed_sources=None
    if "sources" in data:
        if amounts["market"] is None or amounts["quick"] is None:
            raise ValueError("Patvirtintiems šaltiniams reikalingos abi kainos")
        validate_valuation(amounts["market"],amounts["quick"],data["sources"])
        reviewed_sources=[dict(url=s["url"],price=money(s["price"])/100,
            title=str(s.get("title",""))[:300],admin_confirmed=True,currency="EUR")
            for s in data["sources"]]
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,edit_revision,draft_payload,identity_payload,recognition_payload FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return None
        check_edit_revision(data["edit_revision"],row[2])
        if row[0]=="completed" or row[1] is not None or conn.execute(
                "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        previous=row[3] or {}
        saved_acquisition=_saved_acquisition(row[3],row[4],row[5])
        if cost_keys.intersection(data):
            from auto_parts_finance import cost_fields
            acquisition=cost_fields(dict({"kind":saved_acquisition.get("kind","part")},
                **{field:data[field] for field in cost_keys if field in data}))
        else:
            # Older clients omit acquisition fields entirely. A current client
            # sends kind even when the owner deliberately clears the cost.
            acquisition={"kind":"part",**saved_acquisition}
        if "initial_expense" in data:
            raw=data["initial_expense"]
            if raw is not None:
                from auto_parts_finance import normalize
                if not isinstance(raw,dict) or set(raw)!={"amount","date","note"}:
                    raise ValueError("Invalid initial expense")
                normalized=normalize(dict(raw,category="item_cost",activity="cars" if acquisition["kind"]=="car" else "parts",item_id=key))
                acquisition["initial_expense"]={k:normalized[k] for k in ("amount_cents","date","note")}
            else:
                acquisition.pop("initial_expense",None)
        elif "initial_expense" in saved_acquisition:
            acquisition["initial_expense"]=saved_acquisition["initial_expense"]
        same_identity=previous.get("name")==name.strip()
        # A manual override must not inherit evidence for a different quote,
        # regardless of whether the old quote came from the owner or recognition.
        same_quote=(same_identity and previous.get("description")==description.strip()
                    and previous.get("kind", "part")==acquisition["kind"]
                    and all(previous.get(field)==amounts[field] for field in amounts))
        sources=previous.get("sources",[]) if same_quote else []
        if reviewed_sources is not None:
            sources=reviewed_sources
        draft=dict(name=name.strip(),description=description.strip(),**amounts,
                   sources=sources,
                   **acquisition,owner_prepared=True,
                   pricing_state="priced" if all(value is not None for value in amounts.values()) else "needs_price",
                   review_id=str(uuid.uuid4()))
        if reviewed_sources is not None or (same_quote and previous.get("reviewed_by_admin")):
            draft["reviewed_by_admin"]=True
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',note=NULL,
            identity_payload=%s::jsonb,draft_payload=%s::jsonb,recognition_payload=NULL,search_payload=NULL,
            edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
            (json.dumps({k:draft[k] for k in ("name","description")},ensure_ascii=False),json.dumps(draft,ensure_ascii=False),key))
        return {"ok":True,"draft":draft,"edit_revision":row[2]+1,"review_id":draft["review_id"]}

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
        row=conn.execute("""SELECT status,rejected_at,edit_revision,draft_payload,identity_payload,recognition_payload FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return False
        check_edit_revision(expected_revision,row[2])
        if row[0]=="completed" or row[1] is not None or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        acquisition=_saved_acquisition(row[3],row[4],row[5])
        identity.update(acquisition)
        if reviewed is not None:
            reviewed.update(acquisition)
            # Explicitly save reviewed evidence, not inventory. Cancel an obsolete
            # search lease so its eventual result cannot replace this saved review.
            conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',
                note=NULL,search_payload=NULL,recognition_payload=NULL,draft_payload=%s::jsonb,
                identity_payload=%s::jsonb,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
                (json.dumps(reviewed,ensure_ascii=False),json.dumps(identity,ensure_ascii=False),key))
        else:
            conn.execute("""UPDATE auto_parts_valuation_queue SET
                search_payload=CASE WHEN identity_payload->>'name'=%s
                    AND COALESCE(identity_payload->>'description','')=%s
                    THEN search_payload ELSE NULL END,
                draft_payload=CASE WHEN draft_payload->>'name'=%s
                    AND COALESCE(draft_payload->>'description','')=%s
                    AND NOT (%s AND COALESCE(draft_payload->>'reviewed_by_admin'='true',false))
                    THEN draft_payload ELSE NULL END,
                status='needs_review',note=NULL,recognition_payload=NULL,
                identity_payload=%s::jsonb, edit_revision=edit_revision+1, updated_at=now() WHERE id=%s""",
                (identity["name"],identity["description"],identity["name"],identity["description"],review is None,json.dumps(identity,ensure_ascii=False),key))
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
        row=conn.execute("""SELECT status,rejected_at,search_payload,edit_revision,draft_payload,identity_payload,recognition_payload FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return None
        check_edit_revision(expected_revision,row[3])
        if row[0]=="completed" or row[1] is not None or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        # Repricing invalidates the sale quote, not the already recorded actual
        # acquisition. The private identity remains visible on reopening.
        identity.update(_saved_acquisition(row[4],row[5],row[6]))
        prior=row[2] or {}
        if (prior.get("state")=="evaluating" and prior.get("name")==identity["name"]
                and (row[5] or {}).get("description","")==identity["description"]
                and now-prior.get("started_at",0)<120):
            raise store.InventoryConflict("Search already running")
        claim=dict(state="evaluating",name=identity["name"],token=token,started_at=now,
                   search_id=str(uuid.uuid4()),queued_at=now,attempts=1)
        # A new search invalidates the previous quote even for the same name.
        # A manually identified draft must not be overwritten by a stale reserve worker.
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',note=NULL,recognition_payload=NULL,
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
        row=conn.execute("""SELECT status,rejected_at,search_payload,edit_revision,draft_payload,identity_payload,recognition_payload FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row: return None
        check_edit_revision(expected_revision,row[3])
        if row[0]=="completed" or row[1] is not None or conn.execute(
            "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Draft is no longer editable")
        # Repricing invalidates the sale quote, not the already recorded actual
        # acquisition. The private identity remains visible on reopening.
        identity.update(_saved_acquisition(row[4],row[5],row[6]))
        prior=row[2] or {}
        if (prior.get("name")==identity["name"]
                and (row[5] or {}).get("description","")==identity["description"]):
            if prior.get("search_id") and prior.get("state") in ("queued","evaluating"):
                revision=conn.execute("""UPDATE auto_parts_valuation_queue SET
                    edit_revision=edit_revision+CASE WHEN identity_payload IS DISTINCT FROM %s::jsonb THEN 1 ELSE 0 END,
                    identity_payload=%s::jsonb,recognition_payload=NULL WHERE id=%s RETURNING edit_revision""",
                    (json.dumps(identity,ensure_ascii=False),json.dumps(identity,ensure_ascii=False),key)).fetchone()[0]
                return (prior["search_id"],revision) if with_revision else prior["search_id"]
            if prior.get("state")=="evaluating" and now-prior.get("started_at",0)<120:
                raise store.InventoryConflict("Search already running")
        search_id=str(uuid.uuid4())
        payload=dict(state="queued",name=identity["name"],search_id=search_id,queued_at=now)
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',note=NULL,recognition_payload=NULL,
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
                LIMIT 1 FOR UPDATE SKIP LOCKED""",(now,now-_LEASE_SECONDS)).fetchone()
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

def search_claim_current(key, name, token):
    """Fence cancelled or superseded manual jobs before sending a search query."""
    key=request_id(key)
    if not isinstance(token,str) or not token or not isinstance(name,str):
        return False
    import time
    with store.connection() as conn:
        row=conn.execute("""SELECT (q.search_payload->>'started_at')::double precision
            FROM auto_parts_valuation_queue q
            WHERE q.id=%s AND q.status='needs_review' AND q.rejected_at IS NULL
              AND q.search_payload->>'state'='evaluating'
              AND q.search_payload->>'token'=%s AND q.search_payload->>'name'=%s
              AND (q.search_payload->>'started_at')::double precision > %s
              AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory i WHERE i.id=q.id)""",
            (key,token,name,time.time()-_LEASE_SECONDS)).fetchone()
        # Do not dispatch a search whose lease expired during the query.
        return row is not None and _lease_live({"started_at":row[0]},time.time())

def search_for_claim(key, name, token, lookup):
    """Use only the public item identity for lookup; never send free-text notes.
    The existing search compares usable goods. A description mentioning
    defects requires a separate, owner-reviewed condition-specific quote.
    """
    import unicodedata
    permission=lambda: search_claim_current(key,name,token)
    cancelled=(409,{"error":"Juodraštis pakeistas. Ieškokite iš naujo.","prices":[],"candidates":[]})
    if not permission():
        return cancelled
    with store.connection() as conn:
        row=conn.execute("""SELECT identity_payload->>'description'
            FROM auto_parts_valuation_queue WHERE id=%s
            AND search_payload->>'token'=%s""",(key,token)).fetchone()
    if row is None or not permission():
        return cancelled
    description="".join(c for c in unicodedata.normalize("NFKD",row[0] or "").lower()
                        if not unicodedata.combining(c))
    # Conservative: even a negated defect mention needs owner review, rather
    # than assuming an exact OEM proves that the item is in usable condition.
    if re.search(r"\b(?:itruk\w*|suluz\w*|suged\w*|neveik\w*|defekt\w*|dauzt\w*|remontuotin\w*|broken|damaged|cracked|faulty|not\s+working)\b",description):
        return 200,{"prices":[],"candidates":[],"verification":"condition_requires_review",
                    "notice":"Aprašyme minima galima žala ar gedimas. Tvarkingų prekių kainos netinka; patikrinkite tokios pačios būklės skelbimus ir įveskite kainas rankiniu būdu."}
    return lookup(name,permission=permission)

def process_async_search(lookup):
    job=claim_async_search()
    if job is None: return False
    key,name,token=job
    # The administrator may have rejected or replaced a draft after it was
    # leased. Do not send its obsolete identity to external search providers.
    # An already dispatched request cannot be recalled.
    if not search_claim_current(key,name,token):
        return True
    try:
        status,result=search_for_claim(key,name,token,lookup)
        if not isinstance(result,dict): raise ValueError("Invalid search result")
    except Exception:
        status,result=503,{"error":"Paieška laikinai nepasiekiama","prices":[],"candidates":[]}
    finish_search(key,token,status,result,retry_transient=True)
    return True

def finish_search(key, token, status, result, retry_transient=False):
    import time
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
        if (previous.get("state")!="evaluating" or previous.get("token")!=token
                or not _lease_live(previous,time.time())):
            return False
        if conn.execute("SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            return False
        if not _lease_live(previous,time.time()):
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
                rejected_at=now(),recognition_payload=NULL,updated_at=now(),note=NULL,edit_revision=edit_revision+1 WHERE id=%s""",(key,))
    return True

def restore_radar(key, expected_revision):
    """Explicitly reopen the same private car draft, never create inventory."""
    key=request_id(key)
    if type(expected_revision) is not int or expected_revision<0:
        raise ValueError("Missing draft revision")
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT status,rejected_at,edit_revision,upload_intent,photos,draft_payload
            FROM auto_parts_valuation_queue WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        if not row:
            return None
        intent=row[3] or {}
        if intent.get("mode")!="manual_car" or intent.get("radar_id")!=key:
            raise ValueError("Atkurti galima tik su radaru susietą automobilio juodraštį.")
        if row[0]=="completed" or conn.execute(
                "SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            raise store.InventoryConflict("Automobilis jau įrašytas į sandėlį.")
        check_edit_revision(expected_revision,row[2])
        if row[1] is None:
            return {"ok":True,"edit_revision":row[2],"duplicate":True}
        import auto_parts_radar as radar
        radar.initialize(conn)
        source=conn.execute("SELECT status FROM auto_parts_radar_items WHERE id=%s FOR SHARE",(key,)).fetchone()
        if not source or source[0] in ("sold","dismissed"):
            raise store.InventoryConflict("Radaro skelbimas neaktyvus. Pirmiausia patikrinkite jo būseną.")
        store.lock_image_references(conn,row[4])
        draft=row[5]
        if draft is not None:
            draft=dict(draft)
            # Old approval tokens cannot approve a restored draft. Preserve
            # factual inputs, photos and the saved proposal for explicit review.
            draft.pop("review_id",None)
            draft["notice"]="Atkurti anksčiau įvesti duomenys. Prieš patvirtindami patikrinkite kainas ir išlaidas."
        conn.execute("""UPDATE auto_parts_valuation_queue SET status='needs_review',rejected_at=NULL,
            recognition_payload=NULL,search_payload=NULL,note=NULL,draft_payload=%s::jsonb,
            edit_revision=edit_revision+1,updated_at=now() WHERE id=%s""",
            (json.dumps(draft,ensure_ascii=False) if draft is not None else None,key))
        return {"ok":True,"edit_revision":row[2]+1,"duplicate":False}


def valuation(result):
    from auto_parts_market import lithuanian_offer_url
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
        if not lithuanian_offer_url(url) or source.get("currency","EUR")!="EUR":
            raise ValueError("Reserve valuation requires Lithuanian-targeted EUR offers")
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
    # The temporary reserve path must enforce the same dispersion guard
    # as immediate recognition. Keep original checked offers for private
    # review, but do not manufacture a quote from incompatible prices.
    if prices[-1]*2>prices[0]*5:
        return dict(name=name.strip(),description=description.strip(),market=None,
                    quick=None,sources=verified,status="available",pricing_state="needs_price",
                    notice="Patikrintų pasiūlymų kainos labai skiriasi. Kaina nepatvirtinta; patikslinkite komplektaciją ir būklę.")
    n=len(prices)
    market=(prices[(n-1)//2]+prices[n//2]+1)//2
    quick=quick_sale_cents(market)
    if quick<=0: raise ValueError("Invalid quick price")
    return dict(name=name.strip(),description=description.strip(),market=market/100,
                quick=quick/100,sources=verified,status="available")

def apply_one(result):
    key=request_id(result.get("id"))
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("""SELECT photos,status,recognition_payload,edit_revision,
            rejected_at,search_payload,draft_payload FROM auto_parts_valuation_queue
            WHERE id=%s FOR UPDATE""",(key,)).fetchone()
        # The temporary reserve path may only touch an untouched private upload.
        # An active recognition lease or any owner/search/draft work wins.
        if (not row or row[1]!="pending" or row[3]!=0 or
                any(value is not None for value in row[4:7]) or
                (row[2] or {}).get("state")=="running"):
            return False
        photos=row[0]
        if conn.execute("SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone():
            conn.execute("UPDATE auto_parts_valuation_queue SET status='completed',updated_at=now() WHERE id=%s",(key,))
            return True
        if result.get("status")=="needs_review":
            note=result.get("note")
            if not isinstance(note,str) or not note.strip() or len(note)>500: raise ValueError("Invalid review note")
            conn.execute("UPDATE auto_parts_valuation_queue SET status='needs_review',recognition_payload=NULL,note=%s,edit_revision=edit_revision+1,updated_at=now() WHERE id=%s",(note,key))
            return True
        if result.get("status")!="completed": raise ValueError("Invalid result status")
        payload=valuation(result)
        # A worker may NEVER approve an item, expose its photos or create
        # publication jobs. Only the authenticated explicit inventory POST can.
        payload.pop("status",None)
        # Fence reserve results just like a fresh search or manually reviewed quote.
        payload["review_id"]=str(uuid.uuid4())
        conn.execute("""UPDATE auto_parts_valuation_queue
            SET status='needs_review',draft_payload=%s::jsonb,recognition_payload=NULL,note=NULL,edit_revision=edit_revision+1,updated_at=now()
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


def reserve_export_candidate(conn):
    """Match the reserve result fence before exposing any encrypted preview."""
    return conn.execute("""SELECT q.id,q.previews FROM auto_parts_valuation_queue q
        LEFT JOIN auto_parts_inventory i ON i.id=q.id
        WHERE q.status='pending' AND i.id IS NULL AND q.edit_revision=0
          AND q.rejected_at IS NULL AND q.search_payload IS NULL AND q.draft_payload IS NULL
          AND COALESCE(q.recognition_payload->>'state','')<>'running'
        ORDER BY q.created_at ASC,q.id ASC LIMIT 1""").fetchone()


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
            row = reserve_export_candidate(conn)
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
