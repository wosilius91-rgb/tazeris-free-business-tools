"""Bounded customer catalog pages with exact existing visibility rules.

Only lightweight ordering/visibility metadata is scanned. Description is read
for search only; full public card fields are fetched for at most 25
page rows plus one home featured item. Private costs, valuation sources and
owner notes are never selected.
"""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import re
import unicodedata
from urllib.parse import parse_qs
from uuid import UUID

import auto_parts_storage as store


PAGE_SIZE = 24
CURSOR_TTL = 1800
_CURSOR_AAD = b"AUTOVALTA public catalog cursor v2\0"
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_PUBLIC_SQL = """(SELECT coalesce(jsonb_object_agg(k,v),'{}'::jsonb)
    FROM jsonb_each(payload) AS props(k,v)
    WHERE k IN ('name','description','quick','asking_price','sdk','sdk_reviewed','status','sold_at','photo','photos'))"""


class CatalogQueryError(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc)


def _normalize(value):
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def filters(query=""):
    if not isinstance(query, str) or len(query) > 8192:
        raise ValueError("Invalid catalog query")
    values = parse_qs(query, keep_blank_values=True, max_num_fields=8)
    if set(values) - {"q", "kind", "sort", "cursor"} or any(len(value) != 1 for value in values.values()):
        raise ValueError("Invalid catalog filters")
    q, kind, order, cursor = (values.get(key, [default])[0] for key, default in
                              (("q", ""), ("kind", "all"), ("sort", "default"), ("cursor", "")))
    q = q.strip()
    if len(q) > 200 or any(ord(char) < 32 or ord(char) == 127 for char in q):
        raise ValueError("Invalid catalog search")
    if kind not in ("all", "part", "car") or order not in ("default", "low", "high"):
        raise ValueError("Invalid catalog sorting")
    return {"q": _normalize(q), "kind": kind, "sort": order, "cursor": cursor}


def _binding(options):
    return hashlib.sha256(json.dumps([options[key] for key in ("q", "kind", "sort")],
                                     ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _signature(raw):
    from auto_parts_auth import _secret
    return hmac.new(_secret(), _CURSOR_AAD + raw, hashlib.sha256).digest()


def _generation(candidates):
    digest = hashlib.sha256()
    for candidate in candidates:
        digest.update(json.dumps(candidate, separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _encode_cursor(options, snapshot, order_key, generation):
    raw = json.dumps({"v": 2, "at": snapshot.isoformat(), "f": _binding(options), "k": order_key, "g": generation},
                     separators=(",", ":")).encode()
    return _b64(raw) + "." + _b64(_signature(raw))


def _decode_cursor(options, now):
    value = options["cursor"]
    if not value:
        return now, None, None
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,1400}\.[A-Za-z0-9_-]{43}", value):
        raise ValueError("Invalid catalog cursor")
    try:
        encoded, signed = value.split(".")
        raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        signature = base64.b64decode(signed + "=", altchars=b"-_", validate=True)
        # Reject alternate encodings of the same bytes (non-zero unused pad bits).
        if _b64(raw) != encoded or _b64(signature) != signed:
            raise ValueError("Non-canonical catalog cursor")
        if not hmac.compare_digest(_signature(raw), signature):
            raise ValueError("Invalid catalog signature")
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {"v", "at", "f", "k", "g"}
                or type(data["v"]) is not int or data["v"] != 2 or data["f"] != _binding(options)
                or not isinstance(data["g"], str) or not re.fullmatch(r"[0-9a-f]{64}", data["g"])
                or not isinstance(data["at"], str) or len(data["at"]) > 64
                or not isinstance(data["k"], list) or len(data["k"]) != 4
                or any(type(data["k"][index]) is not int or abs(data["k"][index]) >= 2 ** 129 for index in (0, 2, 3))
                or type(data["k"][1]) not in (int, float) or not math.isfinite(data["k"][1])):
            raise ValueError("Invalid catalog cursor payload")
        snapshot = datetime.fromisoformat(data["at"])
        if snapshot.tzinfo is None or not 0 <= (now - snapshot).total_seconds() <= CURSOR_TTL:
            raise ValueError("Expired catalog cursor")
        return snapshot.astimezone(timezone.utc), tuple(data["k"]), data["g"]
    except (ValueError, TypeError, UnicodeError, KeyError, OverflowError, RecursionError) as exc:
        raise ValueError("Invalid or expired catalog cursor") from exc


def _micros(value):
    delta = value.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def _order_key(key, created, price, order):
    missing, amount = 0, 0
    if order != "default":
        try:
            if isinstance(price, bool) or not isinstance(price, (int, float)):
                raise ValueError("Invalid public price")
            amount = float(price)
            if not math.isfinite(amount) or amount <= 0:
                raise ValueError("Invalid public price")
        except (ValueError, TypeError, OverflowError):
            missing, amount = 1, 0
        if order == "high":
            amount = -amount
    return missing, amount, -_micros(created), -int(key)


def renderable(item):
    name = item.get("name")
    price = item.get("asking_price" if item.get("kind") == "car" else "quick")
    try:
        return (isinstance(name, str) and bool(name.strip()) and type(price) in (int, float)
                and math.isfinite(price) and price > 0)
    except (ValueError, TypeError, OverflowError):
        return False


def _visible(payload, now):
    from auto_parts_website import _visible as visible
    return visible(payload, now)


def _public_rows(conn, keys):
    if not keys:
        return {}
    rows = conn.execute("SELECT id," + _PUBLIC_SQL + ",payload->'kind',payload->'website_visible' "
                        "FROM auto_parts_inventory WHERE id=ANY(%s::uuid[])", (keys,)).fetchall()
    return {str(key): {**payload, "id": str(key), "kind": kind, "website_visible": visible}
            for key, payload, kind, visible in rows}


def _project(item):
    from auto_parts_api import public_item
    return public_item(item)


def page(query=""):
    now = _now()
    try:
        options = filters(query)
        snapshot, after, previous_generation = _decode_cursor(options, now)
    except ValueError:
        raise CatalogQueryError("Paieškos nuoroda netinkama arba nebegalioja. Atnaujinkite katalogą ir pakartokite paiešką.") from None
    include_featured = not options["q"] and options["kind"] == "all" and options["sort"] == "default" and after is None
    store.initialize()
    with store.connection() as conn:
        # Use the Python domain date parser, including the exact 30-day
        # sold-item cutoff and invalid-date rejection. Casting arbitrary legacy JSON dates in SQL
        # can fail the complete page or subtly change public visibility.
        text_columns = ",payload->'name',payload->'description'" if options["q"] else ",payload->'name',NULL"
        rows = conn.execute("SELECT id,created_at,payload->'status',payload->'sold_at',"
                            "payload->'website_visible',payload->'kind',"
                            "CASE WHEN payload->>'kind'='car' THEN payload->'asking_price' ELSE payload->'quick' END,"
                            "payload->'sdk',payload->'sdk_reviewed'" + text_columns +
                            " FROM auto_parts_inventory WHERE created_at<=%s "
                            "AND payload->>'status' IN ('available','sold') "
                            "AND payload->'website_visible' IS DISTINCT FROM 'false'::jsonb", (snapshot,)).fetchall()
        candidates, available_keys, available_car_keys = [], set(), set()
        for key, created, status, sold_at, visible, kind, price, sdk, sdk_reviewed, name, description in rows:
            price_key = "asking_price" if kind == "car" else "quick"
            item = {"status": status, "sold_at": sold_at, "website_visible": visible, "kind": kind,
                    price_key: price, "name": name, "sdk": sdk, "sdk_reviewed": sdk_reviewed}
            if not _visible(item, now) or not renderable(item):
                continue
            kind = "car" if kind == "car" else "part"
            if options["kind"] != "all" and options["kind"] != kind:
                continue
            if options["q"]:
                searchable = " ".join(value for value in (name, description) if isinstance(value, str))
                if options["q"] not in _normalize(searchable):
                    continue
            candidates.append((_order_key(key, created, price, options["sort"]), str(key)))
            if status == "available":
                available_keys.add(str(key))
                if kind == "car":
                    available_car_keys.add(str(key))
        candidates.sort()
        # A price/filter edit can move an unseen row behind a keyset boundary.
        # Detect order or membership drift instead of silently omitting that
        # item. New inserts beyond the creation snapshot do not affect this hash.
        generation = _generation(candidates)
        if previous_generation is not None and not hmac.compare_digest(previous_generation, generation):
            raise CatalogQueryError("Katalogas pasikeitė. Atnaujinkite katalogą ir tęskite paiešką.")
        featured_keys = available_car_keys or available_keys
        featured_key = next((key for _, key in candidates if key in featured_keys), None) if include_featured else None
        total = len(candidates)
        remaining = candidates if after is None else [entry for entry in candidates if entry[0] > after]
        selected = remaining[:PAGE_SIZE + 1]
        selected_keys = [key for _, key in selected]
        if featured_key is not None and featured_key not in selected_keys:
            selected_keys.append(featured_key)
        public = _public_rows(conn, selected_keys)
        # Default READ COMMITTED permits an owner to hide/sell a row after the
        # metadata scan. Recheck the new public projection before returning it.
        check_time = _now()
        visible = {key: value for key, value in public.items() if _visible(value, check_time) and renderable(value)}
        total = max(0, total - sum(key not in visible for _, key in selected))
        items = [_project(visible[key]) for _, key in selected[:PAGE_SIZE] if key in visible]
        has_more = len(remaining) > PAGE_SIZE
        next_cursor = _encode_cursor(options, snapshot, selected[PAGE_SIZE - 1][0], generation) if has_more else None
        result = {"items": items, "total": total, "has_more": has_more, "next_cursor": next_cursor}
        if include_featured:
            featured = visible.get(featured_key)
            result["featured"] = _project(featured) if featured is not None and featured.get("status") == "available" else None
        return result


def detail(key, *, require_renderable=False):
    if not isinstance(key, str) or not _UUID.fullmatch(key):
        return None
    key = str(UUID(key))
    store.initialize()
    with store.connection() as conn:
        item = _public_rows(conn, [key]).get(key)
    return _project(item) if item is not None and _visible(item, _now()) and (not require_renderable or renderable(item)) else None


def empty_page(query=""):
    # Validate even inactive routes so an unsupported query never becomes an
    # accidental second API contract. No inventory lookup occurs here.
    try:
        options = filters(query)
        _decode_cursor(options, _now())
    except ValueError:
        raise CatalogQueryError("Paieškos nuoroda netinkama arba nebegalioja. Atnaujinkite katalogą ir pakartokite paiešką.") from None
    result = {"items": [], "total": 0, "has_more": False, "next_cursor": None}
    if not options["q"] and options["kind"] == "all" and options["sort"] == "default" and not options["cursor"]:
        result["featured"] = None
    return result
