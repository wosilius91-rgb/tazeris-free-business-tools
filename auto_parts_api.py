"""Authenticated inventory HTTP API; fail closed when configuration is absent."""
import json, base64, re, time, hashlib
from http.cookies import SimpleCookie
from urllib.parse import urlparse
import auto_parts_auth as auth
import auto_parts_storage as store

def reply(h, status, obj, cookie=None):
    data=json.dumps(obj,ensure_ascii=False).encode()
    h.send_response(status)
    h.send_header("Content-Type","application/json; charset=utf-8")
    h.send_header("Cache-Control","no-store")
    h.send_header("X-Content-Type-Options","nosniff")
    if cookie: h.send_header("Set-Cookie",cookie)
    h.send_header("Content-Length",str(len(data)))
    h.end_headers()
    h.wfile.write(data)

def session_token(h):
    try:
        return SimpleCookie(h.headers.get("Cookie", ""))["auto_parts_session"].value
    except Exception:
        return ""

def session_key(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

def register_session(token):
    with store.connection() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_sessions (
            token_hash text PRIMARY KEY, expires_at timestamptz NOT NULL)""")
        conn.execute("DELETE FROM auto_parts_sessions WHERE expires_at <= now()")
        conn.execute("""INSERT INTO auto_parts_sessions (token_hash, expires_at)
            VALUES (%s, now() + %s * interval '1 second')""", (session_key(token), auth.TTL))

def admin(h):
    token = session_token(h)
    if not auth.valid_session(token):
        return False
    try:
        with store.connection() as conn:
            return conn.execute("""SELECT 1 FROM auto_parts_sessions
                WHERE token_hash=%s AND expires_at > now()""", (session_key(token),)).fetchone() is not None
    except Exception:
        # Fail closed on unavailable storage, or for old stateless sessions.
        return False

def revoke_session(h):
    token = session_token(h)
    if auth.valid_session(token):
        with store.connection() as conn:
            conn.execute("DELETE FROM auto_parts_sessions WHERE token_hash=%s", (session_key(token),))

def body(h,max_bytes=12*1024*1024):
    if h.headers.get("Content-Type","").split(";")[0]!="application/json": raise ValueError("JSON required")
    n=int(h.headers.get("Content-Length","0"))
    if not 0<n<=max_bytes: raise ValueError("Invalid body size")
    return json.loads(h.rfile.read(n))

def photo_paths(item):
    """Keep old single-photo records readable; new records use a bounded gallery."""
    paths = item.get("photos")
    if paths is None:
        paths = [item.get("photo")]
    if not isinstance(paths, list) or not 1 <= len(paths) <= 6:
        raise ValueError("Invalid photo count")
    if any(not isinstance(p, str) or not re.fullmatch(r"/api/image/[0-9a-f]{64}", p) for p in paths):
        raise ValueError("Invalid photo")
    if len(set(paths)) != len(paths) or paths[0] != item.get("photo"):
        raise ValueError("Invalid photo gallery")
    return paths

def has_photo(item, path):
    try:
        return path in photo_paths(item)
    except ValueError:
        return False

def load_item(key):
    with store.connection() as conn:
        row=conn.execute("SELECT id,payload,revision FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone()
    if row is None:
        return None
    item_id,payload,revision=row
    return dict(payload,id=str(item_id),revision=revision)

def image_references(path):
    # Only transfer inventory rows which can reference this exact image.
    with store.connection() as conn:
        rows=conn.execute("""SELECT payload FROM auto_parts_inventory
            WHERE payload->>'photo'=%s OR payload->'photos' @> %s::jsonb""",
            (path,json.dumps([path]))).fetchall()
    return [row[0] for row in rows]

def public_item(x):
    from auto_parts_domain import reviewed_car_offer
    kind = "car" if x.get("kind") == "car" else "part"
    fields = ("id","name","description","status","sold_at","photo","photos")
    result = {k:x[k] for k in fields if k in x}
    if kind == "part" and "quick" in x:
        result["quick"] = x["quick"]
    if kind == "car" and (offer := reviewed_car_offer(x)):
        result.update(asking_price=offer["asking_price"], sdk=offer["sdk"])
        if isinstance(result.get("description"), str):
            result["description"] = "\n".join(line for line in result["description"].splitlines()
                                               if not re.match(r"^\s*SDK\s*[:=]", line, re.I))
    return dict(result,kind=kind)

def publication_intents(item_id, action, quick_price_cents=None):
    import auto_parts_publication as publication
    with store.connection() as conn:
        if action == "close":
            return publication.record_sale_closures(conn, item_id)
        if action == "update":
            return publication.record_price_update_intents(conn, item_id, quick_price_cents)
        raise ValueError("Invalid action")

def handle(h):
    path=urlparse(h.path).path
    if not path.startswith("/api/"): return False
    try:
        import auto_parts_recognition as recognition
        if recognition.handle(h): return True
        import auto_parts_website as website
        if website.handle(h): return True
        import auto_parts_notifications as notifications
        if notifications.handle(h): return True
        import auto_parts_radar as radar
        if radar.handle(h): return True
        if h.command=="GET":
            if path=="/api/session": reply(h,200,{"admin":admin(h)})
            elif path=="/api/preview/config":
                if not admin(h):
                    reply(h,401,{"error":"Unauthorized"})
                else:
                    import auto_parts_settings as settings
                    config=settings.read()
                    reply(h,200,{key:config[key] for key in ("phone","territory","transport_details","services")})
            elif path=="/api/preview/items":
                if not admin(h):
                    reply(h,401,{"error":"Unauthorized"})
                else:
                    # Only approved inventory, never drafts, private prices or financial data.
                    store.initialize()
                    from datetime import datetime, timezone
                    from auto_parts_domain import public_visible
                    now=datetime.now(timezone.utc)
                    fields=("id","name","description","quick","status","photo","photos")
                    items=[dict({k:x[k] for k in fields if k in x},
                                kind="car" if x.get("kind")=="car" else "part")
                           for x in store.list_items() if public_visible(x,now)]
                    reply(h,200,{"items":items})
            elif path=="/api/items":
                # Owner has not authorized launch. Even approved stock is private for now.
                if not admin(h):
                    reply(h,200,{"items":[]})
                else:
                    store.initialize()
                    # Keep historical sales visible to the administrator.
                    reply(h,200,{"items":store.list_items()})
            elif re.fullmatch(r"/api/image/[0-9a-f]{64}",path):
                image_path=path
                is_admin = admin(h)
                if not is_admin and not website.public_image_allowed(image_path):
                    # Only approved, currently visible stock may expose its photos after launch.
                    reply(h,404,{"error":"Not found"});return True
                from auto_parts_image_delivery import photo_response
                item=photo_response(path.rsplit("/",1)[1],urlparse(h.path).query,
                                    authorized=True,public=not is_admin)
                if not item: reply(h,404,{"error":"Not found"})
                else: h.send(200,item[1],item[0])
            elif re.fullmatch(r"/api/items/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/finance-summary",path):
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    from auto_parts_finance import load_item_financial_summary
                    result=load_item_financial_summary(path.split("/")[3])
                    reply(h,200 if result is not None else 404,result if result is not None else {"error":"Not found"})
            elif path=="/api/publication-closures":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    import auto_parts_publication as publication
                    store.initialize()
                    with store.connection() as conn:
                        publication.initialize(conn)
                        rows=conn.execute("""SELECT i.id,i.payload->>'name',l.platform,l.status
                            FROM auto_parts_external_listings l
                            JOIN auto_parts_inventory i ON i.id=l.inventory_id
                            WHERE i.payload->>'status'='sold' AND i.payload->>'kind'='car'
                              AND l.external_id IS NOT NULL
                              AND l.status NOT IN ('closed','confirmed_closed')
                            ORDER BY i.created_at DESC,i.id,l.platform""").fetchall()
                    reply(h,200,{"closures":[dict(item_id=str(key),name=name,platform=platform,status=status)
                        for key,name,platform,status in rows]})
            elif re.fullmatch(r"/api/items/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/publications",path):
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    import auto_parts_publication as publication
                    key=path.split("/")[3]
                    with store.connection() as conn:
                        exists=conn.execute("SELECT 1 FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone()
                        if not exists: reply(h,404,{"error":"Not found"})
                        else: reply(h,200,publication.listing_status(conn,key))
            elif re.fullmatch(r"/api/items/[0-9a-f-]{36}/sale-history",path):
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    from auto_parts_finance import sale_history
                    result=sale_history(path.split("/")[3])
                    reply(h,200 if result is not None else 404,result if result is not None else {"error":"Not found"})
            elif path=="/api/valuation-requests":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    import auto_parts_valuation_queue as queue
                    from urllib.parse import parse_qs
                    focus=parse_qs(urlparse(h.path).query).get("focus",[None])[0]
                    reply(h,200,{"requests":queue.list_requests(focus)})
            elif path=="/api/backup":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    from auto_parts_backup import send_backup
                    send_backup(h,reply)
            elif path=="/api/settings":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    import auto_parts_settings as settings
                    reply(h,200,settings.read())
            elif path=="/api/advertising/plan":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    from auto_parts_advertising import plan
                    from auto_parts_settings import read
                    if urlparse(h.path).query: raise ValueError("Invalid advertising plan query")
                    reply(h,200,plan(read()))
            elif path=="/api/finance":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    from urllib.parse import parse_qs
                    import auto_parts_finance as finance
                    query=parse_qs(urlparse(h.path).query)
                    reply(h,200,finance.load_report(query.get("period",["1m"])[0],query.get("activity",["all"])[0]))
            elif path=="/api/report":
                if not admin(h): reply(h,401,{"error":"Unauthorized"})
                else:
                    from urllib.parse import parse_qs
                    from datetime import datetime, timezone
                    from auto_parts_domain import sales_report
                    period=parse_qs(urlparse(h.path).query).get("period",["7d"])[0]
                    if period not in ("7d","1m","3m","6m","12m"): raise ValueError("Invalid period")
                    store.initialize()
                    reply(h,200,sales_report(store.list_items(),period,datetime.now(timezone.utc)))
            else: reply(h,404,{"error":"Not found"})
        elif h.command=="POST":
            origin=h.headers.get("Origin","")
            from auto_parts_origin import valid_origin
            if not valid_origin(origin):
                reply(h,403,{"error":"Invalid origin"});return True
            if path=="/api/login":
                credentials=body(h)
                store.initialize()
                if not store.reserve_login_attempt(h.client_address[0]):
                    reply(h,429,{"error":"Per daug bandymų. Bandykite vėliau."})
                elif not auth.verify_password(credentials.get("password")):
                    reply(h,401,{"error":"Neteisingas slaptažodis"})
                else:
                    token=auth.issue_session()
                    register_session(token)
                    reply(h,200,{"ok":True},auth.session_cookie(token))
            elif path=="/api/passkey/login/options":
                import auto_parts_passkeys as passkeys
                reply(h,200,passkeys.authentication_options())
            elif path=="/api/passkey/login/verify":
                import auto_parts_passkeys as passkeys
                from webauthn.helpers.exceptions import WebAuthnException
                credentials=body(h,65536)
                if not store.reserve_login_attempt(h.client_address[0]):
                    reply(h,429,{"error":"Per daug bandymų. Bandykite vėliau."})
                else:
                    try:
                        passkeys.authenticate(credentials)
                    except (WebAuthnException, ValueError, TypeError, KeyError):
                        reply(h,401,{"error":"Nepavyko patvirtinti prisijungimo rakto"})
                    else:
                        token=auth.issue_session()
                        register_session(token)
                        reply(h,200,{"ok":True},auth.session_cookie(token))
            elif path in ("/api/passkey/register/options","/api/passkey/register/verify"):
                if not admin(h):
                    reply(h,401,{"error":"Unauthorized"})
                else:
                    import auto_parts_passkeys as passkeys
                    from webauthn.helpers.exceptions import WebAuthnException
                    binding=session_key(session_token(h))
                    if path.endswith("/options"):
                        reply(h,200,passkeys.registration_options(binding))
                    else:
                        try:
                            passkeys.register(body(h,65536),binding)
                        except (WebAuthnException, ValueError, TypeError, KeyError):
                            reply(h,400,{"error":"Nepavyko išsaugoti prisijungimo rakto"})
                        else:
                            reply(h,200,{"ok":True})
            elif path=="/api/logout":
                revoke_session(h)
                reply(h,200,{"ok":True},auth.clear_cookie())
            elif not admin(h): reply(h,401,{"error":"Unauthorized"})
            elif re.fullmatch(r"/api/items/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/publication-observation",path):
                import auto_parts_publication as publication
                try:
                    result=publication.record_manual_observation(path.split("/")[3],body(h,8192))
                except publication.PurchaseListingConflict as exc:
                    reply(h,409,{"error":str(exc)})
                except store.InventoryConflict:
                    reply(h,409,{"error":"Skelbimas jau susietas arba automobilio duomenys pasikeitė. Atnaujinkite sandėlį."})
                else:
                    reply(h,200 if result is not None else 404,result if result is not None else {"error":"Not found"})
            elif path=="/api/settings":
                import auto_parts_settings as settings
                reply(h,200,settings.save(body(h,32768)))
            elif path=="/api/finance":
                import auto_parts_finance as finance
                reply(h,200,finance.save(body(h)))
            elif re.fullmatch(r"/api/items/[0-9a-f-]{36}/sale-correction",path):
                from auto_parts_domain import money
                from auto_parts_finance import uuid
                data=body(h,2048)
                if not isinstance(data,dict) or set(data)!={"actual_price","revision"}:
                    raise ValueError("Invalid sale correction")
                revision=store.correct_sale(uuid(path.split("/")[3]),money(data["actual_price"]),data["revision"])
                reply(h,200,{"revision":revision})
            elif re.fullmatch(r"/api/items/[0-9a-f-]{36}/cost",path):
                import auto_parts_finance as finance
                data=body(h)
                key=finance.uuid(path.split("/")[3])
                item=load_item(key)
                if not item: reply(h,404,{"error":"Not found"})
                elif item["revision"]!=data["revision"]: reply(h,409,{"error":"Conflict"})
                else:
                    fields=finance.cost_fields(data)
                    if "purchase_cost_cents" not in fields: raise ValueError("Actual purchase cost required")
                    revision=store.update_cost(key,fields,item["revision"])
                    reply(h,200,{"revision":revision})
            elif path=="/api/upload":
                data=body(h)
                raw=base64.b64decode(data["data"],validate=True)
                store.initialize()
                key=store.put_image(raw,data["mime"])
                reply(h,201,{"photo":"/api/image/"+key})
            elif path=="/api/valuation-requests":
                import auto_parts_valuation_queue as queue
                data=body(h)
                if "mode" in data and data["mode"] not in ("recognition","search","manual_car","private_photo"):
                    raise ValueError("Invalid upload mode")
                photos=photo_paths(data)
                result=queue.enqueue_details(data["request_id"],photos,data.get("hint",""),mode=data.get("mode"),radar_id=data.get("radar_id"))
                if (result.get("search",{}).get("state") in ("queued","evaluating")
                        or result.get("recognition",{}).get("state") in ("pending","running")):
                    h.wake_search_worker()
                reply(h,202,dict(result,id=data["request_id"]))
            elif re.fullmatch(r"/api/valuation-requests/[0-9a-f-]{36}/recognize",path):
                import auto_parts_valuation_queue as queue
                data=body(h,2048)
                if not isinstance(data,dict) or set(data)!={"edit_revision"}: raise ValueError("Invalid retry")
                result=queue.enqueue_recognition(path.split("/")[3],data["edit_revision"])
                if result is None: reply(h,404,{"error":"Not found"})
                else:
                    h.wake_search_worker()
                    reply(h,202,result)
            elif re.fullmatch(r"/api/valuation-requests/[0-9a-f-]{36}/restore-radar",path):
                import auto_parts_valuation_queue as queue
                data=body(h,2048)
                if not isinstance(data,dict) or set(data)!={"edit_revision","confirm"} or data["confirm"] is not True:
                    raise ValueError("Reikalingas aiškus juodraščio atkūrimo patvirtinimas.")
                result=queue.restore_radar(path.split("/")[3],data["edit_revision"])
                reply(h,200 if result is not None else 404,result if result is not None else {"error":"Not found"})
            elif re.fullmatch(r"/api/valuation-requests/[0-9a-f-]{36}/approve",path):
                result=store.approve_valuation(path.split("/")[3],body(h,32768))
                reply(h,200 if result["duplicate"] else 201,dict(result,approved=True))
            elif re.fullmatch(r"/api/valuation-requests/[0-9a-f-]{36}/draft",path):
                import auto_parts_valuation_queue as queue
                result=queue.save_draft(path.split("/")[3],body(h,200000))
                reply(h,200 if result is not None else 404,result if result is not None else {"error":"Not found"})
            elif re.fullmatch(r"/api/valuation-requests/[0-9a-f-]{36}/search",path):
                import auto_parts_valuation_queue as queue
                data=body(h)
                key=path.split("/")[3]
                name=data["name"]
                if data.get("async") is True:
                    claimed=queue.enqueue_search(key,name,data.get("description",""),data.get("edit_revision"),with_revision=True)
                    if claimed is None:
                        reply(h,404,{"error":"Not found"})
                    else:
                        h.wake_search_worker()
                        reply(h,202,{"search_id":claimed[0],"edit_revision":claimed[1],"state":"queued"})
                    return True
                token=queue.begin_search(key,name,data.get("description",""),data.get("edit_revision"))
                if token is None:
                    reply(h,404,{"error":"Not found"})
                elif not queue.search_claim_current(key,name.strip(),token):
                    # Legacy synchronous clients need the same dispatch fence
                    # as durable background jobs; the owner may have cancelled
                    # the draft since begin_search committed its lease.
                    reply(h,409,{"error":"Juodraštis pakeistas. Ieškokite iš naujo."})
                else:
                    status,result=queue.search_for_claim(key,name.strip(),token,h.price_results)
                    if not queue.finish_search(key,token,status,result):
                        reply(h,409,{"error":"Juodraštis pakeistas. Ieškokite iš naujo."})
                    else:
                        reply(h,status,result)
            elif re.fullmatch(r"/api/valuation-requests/[0-9a-f-]{36}/(identity|reject)",path):
                import auto_parts_valuation_queue as queue
                key=path.split("/")[3]
                if path.endswith("/identity"):
                    data=body(h)
                    review={"review":data["review"]} if "review" in data else {}
                    found=queue.edit_identity(key,data["name"],data.get("description",""),expected_revision=data.get("edit_revision"),**review)
                else:
                    data=body(h)
                    found=queue.reject(key,data.get("edit_revision"))
                reply(h,200 if found else 404,dict(ok=True, **(found if isinstance(found,dict) else {})) if found else {"error":"Not found"})
            elif path=="/api/items":
                from auto_parts_domain import validate_valuation
                data=body(h)
                name=data["name"].strip()
                description=data["description"].strip()
                photo=data["photo"]
                sources=data["sources"]
                if not name or len(name)>200 or not description or len(description)>10000: raise ValueError("Invalid description")
                photos=photo_paths(data)
                for image_path in photos:
                    if not store.get_image(image_path.rsplit("/",1)[1]): raise ValueError("Missing photo")
                market,quick=validate_valuation(data["market"],data["quick"],sources)
                payload=dict(name=name,description=description,photo=photo,photos=photos,market=market/100,quick=quick/100,sources=sources,status="available")
                from auto_parts_finance import cost_fields
                payload.update(cost_fields(data))
                request_id=data.get("request_id")
                # Even the older stock endpoint must approve a known private
                # valuation, not upload directly into inventory without review.
                if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",request_id):
                    raise ValueError("Pirmiausia atverkite vertinimo juodraštį.")
                search_id=data.get("search_id")
                if search_id is not None and (request_id is None or not isinstance(search_id,str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",search_id)):
                    raise ValueError("Invalid search identifier")
                reply(h,201,{"id":store.insert_item(payload,request_id,search_id,data.get("edit_revision"))})
            elif re.fullmatch(r"/api/items/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/car-offer",path):
                from auto_parts_domain import review_car_offer
                data=body(h,2048)
                if (not isinstance(data,dict) or set(data)!={"revision","asking_price","sdk","confirm"}
                        or type(data["revision"]) is not int or data["revision"]<1 or data["confirm"] is not True):
                    raise ValueError("Invalid car offer approval")
                offer=review_car_offer(data["asking_price"],data["sdk"])
                revision=store.save_car_offer(path.split("/")[3],offer,data["revision"])
                reply(h,200,{"revision":revision,"offer":offer,"published":False})
            elif re.fullmatch(r"/api/items/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/price",path):
                from auto_parts_domain import money
                data=body(h)
                key=path.split("/")[3]
                item=load_item(key)
                if not item: reply(h,404,{"error":"Not found"})
                elif item["status"]!="available" or item["revision"]!=data["revision"]:
                    reply(h,409,{"error":"Conflict"})
                else:
                    # Only the warehouse quick-sale price may be published externally.
                    cents=money(data["quick"])
                    if cents<=0 or cents>money(item["market"]): raise ValueError("Quick price must be positive and not exceed market price")
                    revision=item.pop("revision")
                    item.pop("id")
                    item["quick"]=cents/100
                    new_revision=store.update_item(key,item,revision)
                    # update_item records publication intents in the same DB transaction.
                    reply(h,200,{"revision":new_revision,"publication":"not_connected","publication_intents":"recorded_atomically"})
            elif re.fullmatch(r"/api/items/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/sell",path):
                from auto_parts_domain import money
                from datetime import datetime, timezone
                data=body(h)
                key=path.split("/")[3]
                item=load_item(key)
                if not item: reply(h,404,{"error":"Not found"})
                elif item["status"]!="available" or item["revision"]!=data["revision"]: reply(h,409,{"error":"Conflict"})
                else:
                    revision=item.pop("revision")
                    item.pop("id")
                    item.update(status="sold",sold_at=datetime.now(timezone.utc).isoformat(),actual_price_cents=money(data["actual_price"]))
                    new_revision=store.update_item(key,item,revision)
                    # update_item records closure intents in the same DB transaction.
                    reply(h,200,{"revision":new_revision,"publication":"not_connected","closure_intents":"recorded_atomically"})
            else: reply(h,404,{"error":"Not found"})
        else: reply(h,405,{"error":"Method not allowed"})
    except store.InventoryConflict: reply(h,409,{"error":"Šis įkėlimas jau išsaugotas kitu veiksmu, pavadinimu arba nuotraukomis. Atverkite išsaugotą juodraštį." if path=="/api/valuation-requests" else "Ši detalės pateiktis jau išsaugota kitais duomenimis. Patikrinkite sandėlį."})
    except (ValueError,TypeError,KeyError): reply(h,400,{"error":"Invalid request"})
    except Exception as exc:
        # Do not log request data, credentials, secrets or exception messages.
        # A live deployment can fail differently from the isolated test runner.
        if path in ("/api/passkey/login/options", "/api/passkey/login/verify",
                    "/api/passkey/register/options", "/api/passkey/register/verify"):
            import logging, traceback, os
            frames = traceback.extract_tb(exc.__traceback__)
            trace = " > ".join(f"{os.path.basename(f.filename)}:{f.lineno}:{f.name}" for f in frames[-5:])
            try:
                auth._secret()
                secret_ready = True
            except RuntimeError:
                secret_ready = False
            logging.error("Passkey unavailable: route=%s kind=%s session_secret_configured=%s location=%s",
                          path, type(exc).__name__, secret_ready, trace)
            reply(h,503,{"error":"Prisijungimas telefonu laikinai nepasiekiamas. Pabandykite vėliau."})
        else:
            reply(h,503,{"error":"Service unavailable"})
    return True
