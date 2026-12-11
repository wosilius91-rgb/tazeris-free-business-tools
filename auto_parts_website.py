"""Customer website API with a private default and explicit future public mode."""
from datetime import datetime, timezone
import os
import re
from urllib.parse import parse_qs, urlparse

import auto_parts_inquiries as inquiries
import auto_parts_settings as settings
import auto_parts_storage as store
from auto_parts_catalog import CatalogQueryError


def _contacts(raw):
    try:
        phone = inquiries.phone_number(raw.get("phone", ""))
    except inquiries.InquiryError:
        phone = ""
    try:
        email = inquiries.email_address(raw.get("email", ""))
    except inquiries.InquiryError:
        email = ""
    if phone in ("+37060000000", "+37000000000"):
        phone = ""
    if email and (email.rsplit("@", 1)[1] in ("example.com", "example.org", "example.net")
                  or email.rsplit("@", 1)[1].endswith((".example", ".invalid", ".test"))):
        email = ""
    return phone, email


def _configured_for_public(raw):
    return all(check["ready"] for check in _configuration_checks(raw))


def _configuration_checks(raw):
    phone, email = _contacts(raw)
    operator = raw.get("operator_name", "")
    territory = raw.get("territory", "")
    services = raw.get("services", {})
    services = services if isinstance(services, dict) else {}
    transport = raw.get("transport_details", "")
    return [
        {"key": "contact", "label": "Patvirtintas kontaktinis telefonas", "ready": bool(phone)},
        {"key": "operator", "label": "Veiklos vykdytojo duomenys", "ready": isinstance(operator, str) and bool(operator.strip())},
        {"key": "territory", "label": "Paslaugų teritorija", "ready": isinstance(territory, str) and bool(territory.strip())},
        {"key": "services", "label": "Aktyvios paslaugos", "ready": any(services.get(key) is True for key in inquiries.SERVICES)},
        {"key": "transport", "label": "Transporto duomenys, kai paslauga aktyvi",
         "ready": services.get("transport") is not True or isinstance(transport, str) and bool(transport.strip())},
        {"key": "origin", "label": "Viešas HTTPS svetainės adresas", "ready": _public_origin_ready()},
        {"key": "security", "label": "Prieigos ir užklausų apsauga", "ready": _security_ready()},
    ]


def _public_origin_ready():
    from auto_parts_origin import public_origin
    import ipaddress
    try:
        parsed = urlparse(public_origin())
        hostname = (parsed.hostname or "").rstrip(".")
        if parsed.scheme != "https" or not hostname or hostname == "localhost" or hostname.endswith((".localhost", ".local")):
            return False
        try:
            return ipaddress.ip_address(hostname).is_global
        except ValueError:
            return True
    except Exception:
        return False


def _security_ready():
    from auto_parts_auth import _secret
    try:
        _secret()
        return True
    except RuntimeError:
        return False


def _database_ready():
    with store.connection() as conn:
        inquiries.initialize(conn)
        conn.execute("SELECT 1 FROM auto_parts_inquiries LIMIT 1").fetchone()


def public_enabled(config=None):
    """Never publish solely because a phone was saved in private settings."""
    if os.environ.get("AUTO_PARTS_WEBSITE_PUBLIC") != "1":
        return False
    try:
        raw = settings.read() if config is None else config
        if not _configured_for_public(raw):
            return False
        _database_ready()
        return True
    except Exception:
        return False


def readiness():
    raw = {}
    try:
        raw = settings.read()
        _database_ready()
        database = True
    except Exception:
        database = False
    checks = _configuration_checks(raw)
    checks.append({"key": "database", "label": "Užklausų saugojimas", "ready": database})
    # Optional descriptions improve the customer experience without making
    # saving a draft description a separate authorization to publish it.
    services = raw.get("services", {})
    services = services if isinstance(services, dict) else {}
    content_checks = []
    for key, label, service in (
            ("buy_details", "Papildoma supirkimo informacija", "buy"),
            ("pickup_details", "Dalių atsiėmimo tvarka", "parts"),
            ("delivery_details", "Dalių pristatymo galimybės", "parts"),
            ("payment_details", "Atsiskaitymas už dalis", "parts")):
        if services.get(service) is True:
            value = raw.get(key, "")
            content_checks.append({"key": key, "label": label,
                                   "ready": isinstance(value, str) and bool(value.strip())})
    ready = all(check["ready"] for check in checks)
    try:
        from auto_parts_recovery import status as backup_status
        backups = backup_status()
    except Exception:
        # Operational visibility must not prevent the owner from completing
        # business information, and must never expose local backup paths.
        backups = {"configured": False, "healthy": False, "state": "unavailable"}
    return {"ready": ready, "public_enabled": ready and os.environ.get("AUTO_PARTS_WEBSITE_PUBLIC") == "1",
            "checks": checks, "content_checks": content_checks, "backups": backups}


def config():
    raw = settings.read()
    _database_ready()
    phone, email = _contacts(raw)
    mode = "public" if (os.environ.get("AUTO_PARTS_WEBSITE_PUBLIC") == "1"
                        and _configured_for_public(raw)) else "private"
    operator = raw.get("operator_name", "").strip()
    contact = email or phone
    privacy_contact = " · ".join(value for value in (operator, contact) if value)
    return {
        "name": raw.get("name", "AUTOVALTA"), "phone": phone, "email": email,
        "territory": raw.get("territory", ""),
        "transport_details": raw.get("transport_details", "") if (mode == "private" or raw.get("services", {}).get("transport") is True) else "",
        "buy_details": raw.get("buy_details", "") if (mode == "private" or raw.get("services", {}).get("buy") is True) else "",
        **{field: raw.get(field, "") if (mode == "private" or raw.get("services", {}).get("parts") is True) else ""
           for field in ("pickup_details", "delivery_details", "payment_details")},
        "services": {key: raw.get("services", {}).get(key) is True for key in sorted(inquiries.SERVICES)},
        "mode": mode, "accepting_inquiries": True,
        "privacy_contact": privacy_contact,
        "inquiry_photos": {"max_count": inquiries.MAX_PHOTOS, "max_bytes": inquiries.MAX_PHOTO_BYTES,
                           "max_dimension": inquiries.MAX_PHOTO_DIMENSION},
    }


def _visible(item, now):
    from auto_parts_domain import public_visible, reviewed_car_offer
    if item.get("website_visible") is False or (item.get("kind") == "car" and not reviewed_car_offer(item)):
        return False
    try:
        return public_visible(item, now)
    except (ValueError, TypeError, AttributeError):
        return False


def catalog():
    from auto_parts_api import public_item
    store.initialize()
    now = datetime.now(timezone.utc)
    return {"items": [public_item(item) for item in store.list_items() if _visible(item, now)]}


def catalog_page(query=""):
    from auto_parts_catalog import page
    return page(query)


def catalog_item(key, *, require_renderable=False):
    from auto_parts_catalog import detail
    return detail(key, require_renderable=require_renderable)


def public_image_allowed(path):
    if not isinstance(path, str) or not re.fullmatch(r"/api/image/[0-9a-f]{64}", path):
        return False
    if os.environ.get("AUTO_PARTS_WEBSITE_PUBLIC") != "1":
        return False
    from auto_parts_api import image_references, has_photo
    now = datetime.now(timezone.utc)
    try:
        current = config()
        if current["mode"] != "public" or not current["services"]["parts"]:
            return False
        return any(_visible(item, now) and has_photo(item, path) for item in image_references(path))
    except Exception:
        return False


def handle(h):
    path = urlparse(h.path).path
    update = re.fullmatch(r"/api/inquiries/([0-9a-fA-F-]{36})", path)
    erase = re.fullmatch(r"/api/inquiries/([0-9a-fA-F-]{36})/erase", path)
    item_detail = re.fullmatch(r"/api/website/items/([^/]+)", path)
    website_paths = {"/api/website/config", "/api/website/items", "/api/website/inquiries"}
    if path not in website_paths and path not in ("/api/inquiries", "/api/website/readiness") and update is None and erase is None and item_detail is None:
        return False
    from auto_parts_api import admin, body, reply
    try:
        is_admin = admin(h)
        if h.command not in ("GET", "POST"):
            reply(h, 405, {"error": "Šis veiksmas neleidžiamas."})
            return True
        if h.command == "POST":
            from auto_parts_origin import valid_origin
            if not valid_origin(h.headers.get("Origin", "")):
                reply(h, 403, {"error": "Užklausą pateikite šios svetainės formoje."})
                return True
        if path in ("/api/inquiries", "/api/website/readiness") or update is not None or erase is not None:
            if not is_admin:
                reply(h, 401, {"error": "Prisijunkite prie valdymo sistemos."})
                return True
            if path == "/api/website/readiness" and h.command == "GET":
                reply(h, 200, readiness())
            elif path == "/api/inquiries" and h.command == "GET":
                query = parse_qs(urlparse(h.path).query, keep_blank_values=True)
                if set(query) - {"status", "mode", "service", "q", "limit", "offset"} or any(len(value) != 1 for value in query.values()):
                    raise inquiries.InquiryError("Netinkamas užklausų filtras.")
                reply(h, 200, inquiries.list_requests(
                    status=query.get("status", [None])[0], mode=query.get("mode", [None])[0],
                    service=query.get("service", [None])[0], q=query.get("q", [""])[0],
                    limit=int(query.get("limit", ["100"])[0]), offset=int(query.get("offset", ["0"])[0])))
            elif update is not None and h.command == "POST":
                reply(h, 200, inquiries.update_status(update.group(1), body(h, 2048)))
            elif erase is not None and h.command == "POST":
                reply(h, 200, inquiries.erase(erase.group(1), body(h, 2048)))
            else:
                reply(h, 405, {"error": "Šis veiksmas neleidžiamas."})
            return True
        if not is_admin and os.environ.get("AUTO_PARTS_WEBSITE_PUBLIC") != "1":
            reply(h, 401, {"error": "Šiuo metu svetainė prieinama tik savininkui."})
            return True
        current = config()
        if not is_admin and current["mode"] != "public":
            reply(h, 401, {"error": "Šiuo metu svetainė prieinama tik savininkui."})
            return True
        if h.command == "GET" and path == "/api/website/config":
            reply(h, 200, current)
        elif h.command == "GET" and path == "/api/website/items":
            from auto_parts_catalog import empty_page
            query = urlparse(h.path).query
            reply(h, 200, catalog_page(query) if current["mode"] == "private" or current["services"]["parts"] else empty_page(query))
        elif h.command == "GET" and item_detail is not None:
            if urlparse(h.path).query:
                raise ValueError("Unexpected detail query")
            item = catalog_item(item_detail.group(1), require_renderable=True) if current["mode"] == "private" or current["services"]["parts"] else None
            reply(h, 200 if item is not None else 404, {"item": item} if item is not None else {"error": "Prekė nepasiekiama."})
        elif h.command == "POST" and path == "/api/website/inquiries":
            # An administrator using a public site creates a real customer
            # inquiry; private preparation stays distinctly marked internal.
            if int(h.headers.get("Content-Length", "0")) > inquiries.MAX_REQUEST_BYTES:
                reply(h, 413, {"error": "Nuotraukos per didelės. Pridėkite iki 3 nuotraukų po 1 MB."})
                return True
            result = inquiries.create(body(h, inquiries.MAX_REQUEST_BYTES), mode=current["mode"],
                                      client_address=h.client_address[0], config=current)
            reply(h, 200 if result["duplicate"] else 201, result)
        else:
            reply(h, 405, {"error": "Šis veiksmas neleidžiamas."})
    except CatalogQueryError as exc:
        reply(h, 400, {"error": str(exc)})
    except inquiries.InquiryError as exc:
        reply(h, exc.status, {"error": str(exc)})
    except (ValueError, TypeError, KeyError):
        reply(h, 400, {"error": "Patikrinkite pateiktus duomenis."})
    except Exception:
        # Do not log names, contacts, message bodies, identifiers, or DB errors.
        reply(h, 503, {"error": "Užklausų sistema laikinai nepasiekiama. Pabandykite dar kartą."})
    return True
