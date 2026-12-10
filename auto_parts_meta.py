"""Read-only, owner-initiated Meta Page authorization check. No publishing.

Credentials are provisioned in the hosting secret store, never in the browser,
repository, backup, or API response. Verification is not authorization to post.
"""
import os
import re
import time
import urllib.request
from urllib.parse import urlencode, urlparse

PAGE_ID = "61597193860974"
GRAPH_ROOT = "https://graph.facebook.com/v27.0/"
REQUIRED_SCOPES = frozenset(("pages_manage_posts", "pages_read_engagement", "pages_show_list"))
KEYS = ("AUTO_PARTS_META_APP_ID", "AUTO_PARTS_META_APP_TOKEN", "AUTO_PARTS_META_PAGE_TOKEN")


def _credentials():
    app_id, app_token, page_token = (os.getenv(key, "").strip() for key in KEYS)
    if not re.fullmatch(r"[0-9]{5,30}", app_id):
        return None
    if not all(re.fullmatch(r"[A-Za-z0-9_|.-]{15,2048}", token)
               for token in (app_token, page_token)):
        return None
    return app_id, app_token, page_token


def _result(configured, state, notice):
    return {"configured": configured, "state": state, "notice": notice,
            "page_id": PAGE_ID, "publishing_enabled": False}


def configuration():
    if not _credentials():
        return _result(False, "not_connected", "Meta API dar neprijungta. Reikia oficialios Meta programos ir jos AUTOVALTA puslapio leidimų. Skelbimai išjungti.")
    return _result(True, "not_tested", "Meta raktai nustatyti hostinge. Patikrinkite leidimus; skelbimai išjungti.")


def _graph(endpoint, parameters, token):
    # Reuse the bounded, strict JSON transport from recognition. No redirects,
    # no raw Graph errors or URLs in logs. Debug input_token is sent only to Meta.
    from auto_parts_recognition import _NoRedirect, _read_bounded, _strict_provider_json
    if endpoint not in ("debug_token", "me"):
        raise ValueError("Invalid Graph endpoint")
    url = GRAPH_ROOT + endpoint + "?" + urlencode(parameters)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
        "Accept": "application/json", "User-Agent": "AUTOVALTA/1.0"}, method="GET")
    deadline = time.monotonic() + 8
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=8) as response:
            if response.geturl() != url:
                raise ValueError("Unexpected Graph URL")
            data = _strict_provider_json(_read_bounded(response, deadline, 65536))
        if not isinstance(data, dict) or data.get("error"):
            raise ValueError("Invalid Graph response")
        return data
    except Exception:
        raise ValueError("Graph request failed") from None


def _valid_permissions(data, app_id):
    if (not isinstance(data, dict) or data.get("is_valid") is not True
            or data.get("error") or data.get("type") != "PAGE"
            or data.get("app_id") != app_id
            or data.get("profile_id", PAGE_ID) != PAGE_ID):
        return False
    for field in ("expires_at", "data_access_expires_at"):
        expiry = data.get(field)
        if expiry is not None and (type(expiry) is not int or expiry < 0
                or (expiry != 0 and expiry <= int(time.time()))):
            return False
    scopes = data.get("scopes")
    if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes) or not REQUIRED_SCOPES.issubset(scopes):
        return False
    granular = data.get("granular_scopes", [])
    if not isinstance(granular, list):
        return False
    for entry in granular:
        if not isinstance(entry, dict) or not isinstance(entry.get("scope"), str):
            return False
        if entry["scope"] in REQUIRED_SCOPES and "target_ids" in entry:
            ids = entry["target_ids"]
            if not isinstance(ids, list) or not all(type(i) in (str, int) for i in ids) or PAGE_ID not in [str(i) for i in ids]:
                return False
    return True


def test_connection():
    config = _credentials()
    if not config:
        return configuration()
    app_id, app_token, page_token = config
    try:
        debug = _graph("debug_token", {"input_token": page_token}, app_token).get("data")
        if not _valid_permissions(debug, app_id):
            return _result(True, "permissions_unverified", "Meta rakto tipas, programos tapatybė, galiojimas arba būtinos puslapio teisės nepatvirtintos. Skelbimai išjungti.")
        page = _graph("me", {"fields": "id"}, page_token)
        if page.get("id") != PAGE_ID:
            return _result(True, "wrong_page", "Raktas nesusietas su oficialiu AUTOVALTA puslapiu. Skelbimai išjungti.")
        if _credentials() != config:
            return _result(False, "changed", "Meta nustatymai pasikeitė patikros metu. Skelbimai išjungti.")
        return _result(True, "permissions_verified", "Meta patvirtino AUTOVALTA puslapio tapatybę ir būtinas rakto teises. Tik skaitymo patikra; publikavimas neišbandytas ir išjungtas.")
    except Exception:
        return _result(True, "unavailable", "Meta ryšio arba rakto patvirtinti nepavyko. Skelbimai išjungti.")


def handle(h):
    if urlparse(h.path).path != "/api/meta/page":
        return False
    from auto_parts_api import admin, body, reply
    from auto_parts_origin import valid_origin
    if h.command == "POST" and not valid_origin(h.headers.get("Origin", "")):
        reply(h, 403, {"error": "Neleistina užklausos kilmė."})
    elif not admin(h):
        reply(h, 401, {"error": "Prisijunkite prie valdymo sistemos."})
    elif h.command == "GET":
        reply(h, 200, configuration())
    elif h.command == "POST":
        try:
            if body(h, 1024) != {"action": "test"}:
                raise ValueError("Invalid action")
        except (ValueError, TypeError, RecursionError):
            reply(h, 400, {"error": "Leidžiama tik Meta ryšio patikra."})
        else:
            reply(h, 200, test_connection())
    else:
        reply(h, 405, {"error": "Neleistinas veiksmas."})
    return True
