"""Private, disconnected listing radar preparation.

This module stores owner preferences and text-only observations. It has no
Facebook client, credentials, worker, scheduler or notification delivery path.
``ingest`` is a local foundation for a separately authorized future adapter;
the only HTTP entry point is an authenticated owner manually saving an observation.
There is no automated ingestion or connection endpoint.
"""
import base64
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import logging
import re
import unicodedata
from urllib.parse import parse_qs, urlsplit
import uuid

import auto_parts_storage as store


STATUSES = ("new", "seen", "contacted", "dismissed", "sold")
PAGE_SIZE = 24
MAX_GROUPS = 500
CURSOR_TTL = 1800
MAX_PRICE = Decimal("1000000")
DEFAULT_CAR_BUDGET = 1000
MIN_CAR_PROFIT = Decimal("100")
CAR_COST_FIELDS = ("repair", "collection", "preparation", "transaction", "reserve")
# An opportunity is only an owner-assessed candidate, not an independently verified offer.
_OPPORTUNITY_WHERE = """status IN ('new','seen','contacted')
    AND (payload->>'price')::numeric <= %s
    AND payload->'assessment'->>'verification' = 'owner_reported'
    AND payload->'assessment'->'review_confirmed' = 'true'::jsonb
    AND (payload->'assessment'->>'purchase')::numeric = (payload->>'price')::numeric
    AND COALESCE((payload->'assessment'->>'target_resale')::numeric, (payload->'assessment'->>'resale')::numeric) - (payload->>'price')::numeric >= 100
    AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory AS owned
        WHERE owned.id=auto_parts_radar_items.id
        AND owned.payload->>'radar_source_id'=auto_parts_radar_items.id::text)"""


def _car_budget(settings, business_budget=DEFAULT_CAR_BUDGET):
    """A search preference can narrow, but never override, the business cap."""
    maximum = settings.get("max_price")
    return business_budget if maximum is None else min(business_budget, maximum)


def _business_budget(conn):
    from auto_parts_settings import initialize as initialize_settings, DEFAULTS
    initialize_settings(conn)
    row = conn.execute("SELECT payload FROM auto_parts_business_settings WHERE singleton").fetchone()
    cents = (row[0] if row else DEFAULTS).get("purchase_budget_cents", DEFAULTS["purchase_budget_cents"])
    if type(cents) is not int or cents < 0:
        raise RuntimeError("Invalid business purchase budget")
    return Decimal(cents) / 100
_HOSTS = frozenset(("facebook.com", "www.facebook.com", "m.facebook.com", "mbasic.facebook.com"))
_GROUP_ID = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_CURSOR_AAD = b"AUTOVALTA private radar cursor v1\0"
_ITEM_FIELDS = ("title", "text", "url", "group", "price", "currency", "location", "published_at")


class RadarError(ValueError):
    status = 400


class RadarConflict(RadarError):
    status = 409


class RadarNotFound(RadarError):
    status = 404


def _now():
    return datetime.now(timezone.utc)


def _iso(value):
    return value.astimezone(timezone.utc).isoformat()


def _text(value, limit, label, *, required=False, multiline=False):
    if not isinstance(value, str) or len(value) > limit:
        raise RadarError(f"Patikrinkite lauką „{label}“.")
    if any((unicodedata.category(char) in ("Cc", "Cs") and
            (not multiline or char not in "\r\n\t")) for char in value):
        raise RadarError(f"Patikrinkite lauką „{label}“.")
    value = unicodedata.normalize("NFC", value).strip()
    if required and not value:
        raise RadarError(f"Užpildykite lauką „{label}“.")
    return value


def normalize(value):
    """Literal phone-friendly search; display text keeps its original accents."""
    value = unicodedata.normalize("NFKD", value).casefold()
    return " ".join("".join(char for char in value if unicodedata.category(char) != "Mn").split())


def _identifier(value):
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise RadarError("Netinkamas įrašo identifikatorius. Atnaujinkite sąrašą.")
    parsed = uuid.UUID(value)
    if not parsed.int:
        raise RadarError("Netinkamas įrašo identifikatorius. Atnaujinkite sąrašą.")
    return str(parsed)


def _revision(value):
    if type(value) is not int or not 1 <= value < 2 ** 63:
        raise RadarError("Netinkama įrašo versija. Atnaujinkite sąrašą.")
    return value


def _object(data, fields):
    if not isinstance(data, dict) or set(data) != set(fields):
        raise RadarError("Patikrinkite radaro užklausos laukus.")
    return data


def _money(value):
    if value is None:
        return None
    if type(value) not in (int, float):
        raise RadarError("Kaina turi būti nuo 0 iki 1 000 000 Eur, ne daugiau kaip dviejų skaitmenų po kablelio.")
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount <= MAX_PRICE or amount != amount.quantize(Decimal("0.01")):
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise RadarError("Kaina turi būti nuo 0 iki 1 000 000 Eur, ne daugiau kaip dviejų skaitmenų po kablelio.") from None
    cents = int(amount * 100)
    return cents / 100 if cents % 100 else cents // 100


def default_settings():
    return {"include": [], "exclude": [], "locations": [], "min_price": None,
            "max_price": None, "unknown_price": "include", "unknown_location": "include",
            "notifications": False}


def validate_settings(value):
    _object(value, default_settings())
    result = {}
    for key, label in (("include", "Ieškomi žodžiai"), ("exclude", "Atmetami žodžiai"), ("locations", "Vietovės")):
        entries = value[key]
        if not isinstance(entries, list) or len(entries) > 20:
            raise RadarError(f"Lauke „{label}“ galima įrašyti iki 20 frazių.")
        result[key], seen = [], set()
        for entry in entries:
            entry = " ".join(_text(entry, 80, label, required=True).split())
            normalized = normalize(entry)
            if not normalized:
                raise RadarError(f"Lauke „{label}“ įrašykite netuščią frazę.")
            if normalized not in seen:
                result[key].append(entry)
                seen.add(normalized)
    result["min_price"], result["max_price"] = _money(value["min_price"]), _money(value["max_price"])
    if (result["min_price"] is not None and result["max_price"] is not None
            and result["min_price"] > result["max_price"]):
        raise RadarError("Mažiausia kaina negali būti didesnė už didžiausią.")
    for key in ("unknown_price", "unknown_location"):
        if value[key] not in ("include", "exclude"):
            raise RadarError("Pasirinkite, ar įtraukti skelbimus be kainos arba vietovės.")
        result[key] = value[key]
    if type(value["notifications"]) is not bool:
        raise RadarError("Patikrinkite pranešimų pasirinkimą.")
    result["notifications"] = value["notifications"]
    return result


def _facebook_path(value):
    value = _text(value, 2048, "Facebook nuoroda", required=True)
    if any(char.isspace() for char in value) or "\\" in value:
        raise RadarError("Įrašykite originalią Facebook grupės arba skelbimo nuorodą.")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or parsed.hostname not in _HOSTS
                or parsed.netloc.lower() not in _HOSTS or parsed.port is not None
                or parsed.username or parsed.password or "%" in parsed.path):
            raise ValueError
    except (ValueError, UnicodeError):
        raise RadarError("Tinka tik originalios https://www.facebook.com/groups/… nuorodos.") from None
    # Tracking query strings and fragments are never persisted or fetched.
    return parsed.path


def _source_id(value):
    if value.isascii() and value.isdigit():
        value = str(int(value))
        if value == "0":
            raise RadarError("Netinkamas Facebook grupės arba skelbimo numeris.")
    return value.lower()


def group_url(value):
    match = re.fullmatch(r"/groups/(" + _GROUP_ID + r")/?", _facebook_path(value))
    if not match:
        raise RadarError("Įrašykite grupės nuorodą /groups/…; trumpos /share/ nuorodos netinka.")
    group = _source_id(match.group(1))
    return "https://www.facebook.com/groups/" + group + "/"


def post_url(value):
    match = re.fullmatch(r"/groups/(" + _GROUP_ID + r")/(?:posts|permalink)/([0-9]{1,32})/?", _facebook_path(value))
    if not match:
        raise RadarError("Skelbimui reikia originalios grupės įrašo /groups/…/posts/… nuorodos.")
    group, post = _source_id(match.group(1)), _source_id(match.group(2))
    return "https://www.facebook.com/groups/" + group + "/posts/" + post + "/"


def _group_values(data):
    name = _text(data["name"], 120, "Grupės pavadinimas", required=True)
    url = group_url(data["url"])
    if type(data["enabled"]) is not bool:
        raise RadarError("Patikrinkite grupės pasirinkimą.")
    return name, url, data["enabled"]


def initialize(conn):
    objects = """SELECT to_regclass('auto_parts_radar_config'), to_regclass('auto_parts_radar_groups'),
        to_regclass('auto_parts_radar_items'), to_regclass('auto_parts_radar_groups_active_url'),
        to_regclass('auto_parts_radar_items_recent')"""
    def current_schema():
        return (all(conn.execute(objects).fetchone()) and
                conn.execute("""SELECT NOT attnotnull FROM pg_attribute
                    WHERE attrelid='auto_parts_radar_items'::regclass
                    AND attname='group_id' AND NOT attisdropped""").fetchone()[0] and
                conn.execute("""SELECT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conrelid='auto_parts_radar_items'::regclass
                    AND conname='auto_parts_radar_items_status_v2_check')""").fetchone()[0])
    if current_schema():
        return
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('autovalta-radar-schema-v1',0))")
    if current_schema():
        return
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_radar_config (
        id smallint PRIMARY KEY CHECK (id=1), settings jsonb NOT NULL,
        revision bigint NOT NULL DEFAULT 1 CHECK (revision>0),
        feed_revision bigint NOT NULL DEFAULT 1 CHECK (feed_revision>0))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_radar_groups (
        id uuid PRIMARY KEY, name text NOT NULL, url text NOT NULL,
        enabled boolean NOT NULL DEFAULT false,
        creation_hash text NOT NULL CHECK (length(creation_hash)=64),
        revision bigint NOT NULL DEFAULT 1 CHECK (revision>0),
        deleted_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now())""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS auto_parts_radar_groups_active_url
        ON auto_parts_radar_groups (url) WHERE deleted_at IS NULL""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_radar_items (
        id uuid PRIMARY KEY, group_id uuid REFERENCES auto_parts_radar_groups(id),
        source_key text NOT NULL UNIQUE, payload jsonb NOT NULL, search_text text NOT NULL,
        content_hash text NOT NULL CHECK (length(content_hash)=64),
        status text NOT NULL DEFAULT 'new' CHECK (status IN ('new','seen','contacted','dismissed')),
        revision bigint NOT NULL DEFAULT 1 CHECK (revision>0),
        first_seen_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())""")
    # Existing group observations retain their foreign keys; standalone portal
    # observations have no Facebook group. No rows are removed or rewritten.
    conn.execute("ALTER TABLE auto_parts_radar_items ALTER COLUMN group_id DROP NOT NULL")
    # Keep sold observations for audit and deduplication; migrate the existing
    # status constraint without removing or rewriting any inventory/radar rows.
    if not conn.execute("""SELECT EXISTS (SELECT 1 FROM pg_constraint
            WHERE conrelid='auto_parts_radar_items'::regclass
            AND conname='auto_parts_radar_items_status_v2_check')""").fetchone()[0]:
        conn.execute("ALTER TABLE auto_parts_radar_items DROP CONSTRAINT IF EXISTS auto_parts_radar_items_status_check")
        conn.execute("""ALTER TABLE auto_parts_radar_items ADD CONSTRAINT auto_parts_radar_items_status_v2_check
            CHECK (status IN ('new','seen','contacted','dismissed','sold'))""")
    conn.execute("""CREATE INDEX IF NOT EXISTS auto_parts_radar_items_recent
        ON auto_parts_radar_items (first_seen_at DESC,id DESC)""")
    conn.execute("""INSERT INTO auto_parts_radar_config (id,settings) VALUES (1,%s::jsonb)
        ON CONFLICT (id) DO NOTHING""", (json.dumps(default_settings()),))


def _config(conn, *, write=False):
    row = conn.execute("SELECT settings,revision,feed_revision FROM auto_parts_radar_config WHERE id=1 "
                       + ("FOR UPDATE" if write else "FOR SHARE")).fetchone()
    if row is None:
        raise RuntimeError("Radar settings unavailable")
    return row


def _check_revision(expected, actual):
    if _revision(expected) != actual:
        raise RadarConflict("Duomenys jau pasikeitė kitame lange. Įkelkite naujausius ir pakartokite veiksmą.")


def _group(row):
    return dict(zip(("id", "name", "url", "enabled", "revision"), (str(row[0]), *row[1:5])))


def _state(conn, config=None):
    config = config or _config(conn)
    groups = conn.execute("""SELECT id,name,url,enabled,revision FROM auto_parts_radar_groups
        WHERE deleted_at IS NULL ORDER BY created_at DESC,id DESC""").fetchall()
    counts = dict.fromkeys(STATUSES, 0)
    counts.update(dict(conn.execute("SELECT status,count(*) FROM auto_parts_radar_items GROUP BY status").fetchall()))
    cap = _car_budget(config[0], _business_budget(conn))
    opportunities = conn.execute("SELECT count(*) FROM auto_parts_radar_items WHERE " + _OPPORTUNITY_WHERE,
                                 (cap,)).fetchone()[0]
    return {"connection": "disconnected", "monitoring": False, "can_enable": False,
            "notifications_active": False, "max_groups": MAX_GROUPS, "revision": config[1], "settings": config[0],
            "opportunity_budget": float(cap),
            "groups": [_group(row) for row in groups], "counts": {"all": sum(counts.values()) - counts["sold"], "opportunities": opportunities, **counts},
            "last_checked_at": None}


def state():
    with store.connection() as conn:
        initialize(conn)
        return _state(conn)


def update_settings(data):
    _object(data, ("revision", "settings"))
    expected, settings = _revision(data["revision"]), validate_settings(data["settings"])
    with store.connection() as conn:
        initialize(conn)
        current = _config(conn, write=True)
        _check_revision(expected, current[1])
        if settings != current[0]:
            conn.execute("UPDATE auto_parts_radar_config SET settings=%s::jsonb,revision=revision+1,"
                         "feed_revision=feed_revision+%s WHERE id=1",
                         (json.dumps(settings, ensure_ascii=False), int(_car_budget(settings) != _car_budget(current[0]))))
        return _state(conn)


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def add_group(data):
    _object(data, ("revision", "id", "name", "url", "enabled"))
    expected, key = _revision(data["revision"]), _identifier(data["id"])
    name, url, enabled = _group_values(data)
    creation_hash = _hash([name, url, enabled])
    with store.connection() as conn:
        initialize(conn)
        current = _config(conn, write=True)
        existing = conn.execute("SELECT creation_hash,deleted_at FROM auto_parts_radar_groups WHERE id=%s", (key,)).fetchone()
        if existing:
            if existing[1] is not None:
                raise RadarConflict("Ši grupė jau pašalinta. Atnaujinkite grupių sąrašą.")
            if not hmac.compare_digest(existing[0], creation_hash):
                raise RadarConflict("Šis įkėlimas jau panaudotas kitai grupei. Atnaujinkite grupių sąrašą.")
            # A lost response may be retried after later edits. Return current
            # state; never overwrite it with the original create request.
            return _state(conn, current)
        _check_revision(expected, current[1])
        if conn.execute("SELECT count(*) FROM auto_parts_radar_groups WHERE deleted_at IS NULL").fetchone()[0] >= MAX_GROUPS:
            raise RadarError(f"Galima paruošti ne daugiau kaip {MAX_GROUPS} grupių.")
        if conn.execute("SELECT 1 FROM auto_parts_radar_groups WHERE url=%s AND deleted_at IS NULL", (url,)).fetchone():
            raise RadarConflict("Ši grupė jau yra sąraše.")
        conn.execute("""INSERT INTO auto_parts_radar_groups (id,name,url,enabled,creation_hash)
            VALUES (%s,%s,%s,%s,%s)""", (key, name, url, enabled, creation_hash))
        conn.execute("UPDATE auto_parts_radar_config SET revision=revision+1 WHERE id=1")
        return _state(conn)


def edit_group(key, data):
    key = _identifier(key)
    _object(data, ("revision", "name", "url", "enabled"))
    expected = _revision(data["revision"])
    name, url, enabled = _group_values(data)
    with store.connection() as conn:
        initialize(conn)
        current = _config(conn, write=True)
        _check_revision(expected, current[1])
        existing = conn.execute("SELECT name,url,enabled FROM auto_parts_radar_groups WHERE id=%s AND deleted_at IS NULL", (key,)).fetchone()
        if existing is None:
            raise RadarNotFound("Grupė nerasta. Atnaujinkite sąrašą.")
        if conn.execute("SELECT 1 FROM auto_parts_radar_groups WHERE url=%s AND id<>%s AND deleted_at IS NULL", (url, key)).fetchone():
            raise RadarConflict("Ši grupė jau yra sąraše.")
        if (name, url, enabled) != existing:
            conn.execute("""UPDATE auto_parts_radar_groups SET name=%s,url=%s,enabled=%s,
                revision=revision+1,updated_at=now() WHERE id=%s""", (name, url, enabled, key))
            conn.execute("UPDATE auto_parts_radar_config SET revision=revision+1 WHERE id=1")
        return _state(conn)


def delete_group(key, data):
    key = _identifier(key)
    _object(data, ("revision",))
    expected = _revision(data["revision"])
    with store.connection() as conn:
        initialize(conn)
        current = _config(conn, write=True)
        _check_revision(expected, current[1])
        row = conn.execute("""UPDATE auto_parts_radar_groups SET enabled=false,deleted_at=now(),
            revision=revision+1,updated_at=now() WHERE id=%s AND deleted_at IS NULL RETURNING id""", (key,)).fetchone()
        if row is None:
            raise RadarNotFound("Grupė nerasta. Atnaujinkite sąrašą.")
        conn.execute("UPDATE auto_parts_radar_config SET revision=revision+1 WHERE id=1")
        return _state(conn)


def monitoring(data):
    _object(data, ("enabled",))
    if type(data["enabled"]) is not bool:
        raise RadarError("Patikrinkite stebėjimo pasirinkimą.")
    if data["enabled"]:
        raise RadarConflict("Facebook dar neprijungtas. Stebėjimą bus galima paleisti tik atskirai prijungus ir patvirtinus paleidimą.")
    return state()


def portal_original(value):
    """Recognize only direct listing URLs, without contacting any portal."""
    value = _text(value, 2048, "Originali skelbimo nuoroda", required=True)
    if any(char.isspace() for char in value) or "\\" in value:
        raise RadarError("Įrašykite tiesioginę skelbimo nuorodą.")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.netloc.lower() != host or parsed.username or parsed.password or parsed.port is not None:
            raise ValueError
        host = host.removeprefix("www.")
        # Official mobile variants share the same listing ID as the desktop portal.
        host = {"m.autoplius.lt": "autoplius.lt", "m.skelbiu.lt": "skelbiu.lt"}.get(host, host)
        path = parsed.path
        if host in ("autoplius.lt", "skelbiu.lt"):
            match = re.fullmatch(r"/skelbimai/[A-Za-z0-9][A-Za-z0-9._~-]*-([0-9]{5,15})\.html", path)
            label = {"autoplius.lt": "Autoplius.lt", "skelbiu.lt": "Skelbiu.lt"}[host]
        elif host == "autogidas.lt":
            match = re.fullmatch(r"/skelbimas/(?:[A-Za-z0-9._~-]+-)?([0-9]{5,15})\.html", path)
            label = "Autogidas.lt"
        elif host in ("facebook.com", "m.facebook.com", "mbasic.facebook.com") and path.startswith("/groups/"):
            original = post_url(value)
            return original, original, "Facebook grupė"
        elif host in ("facebook.com", "m.facebook.com"):
            match = re.fullmatch(r"/marketplace/item/([0-9]{5,30})/?", path)
            host, label = "facebook.com", "Facebook Marketplace"
        else:
            raise ValueError
        if not match:
            raise ValueError
        canonical_host = "www." + host if host in ("skelbiu.lt", "facebook.com") else host
        canonical_path = "/marketplace/item/" + match[1] + "/" if host == "facebook.com" else path
        return "https://" + canonical_host + canonical_path, "portal:" + host + ":" + match[1], label
    except (ValueError, UnicodeError):
        raise RadarError("Įrašykite originalų Autoplius, Autogidas, Skelbiu arba Facebook grupės ar Marketplace skelbimą, ne paieškos ar bendrinimo nuorodą.") from None


def _listing(data, *, standalone=False):
    required = {"url", "title", "currency"}
    optional = {"text", "price", "location", "published_at"}
    if not isinstance(data, dict) or not required.issubset(data) or set(data) - required - optional:
        raise RadarError("Netinkami skelbimo duomenys.")
    if data["currency"] != "EUR":
        raise RadarError("Radaras priima tik patvirtintas kainas eurais; valiutos neperskaičiuojamos.")
    published = data.get("published_at")
    if published is not None:
        try:
            if not isinstance(published, str) or len(published) > 40:
                raise ValueError
            stamp = datetime.fromisoformat(published.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError
            published = _iso(stamp)
        except (ValueError, OverflowError):
            raise RadarError("Netinkama skelbimo paskelbimo data.") from None
    return {"url": portal_original(data["url"])[0] if standalone else post_url(data["url"]), "title": _text(data["title"], 200, "Skelbimo pavadinimas", required=True),
            "text": _text(data.get("text", ""), 4000, "Skelbimo tekstas", multiline=True),
            "price": _money(data.get("price")), "currency": "EUR",
            "location": _text(data.get("location", ""), 120, "Skelbimo vietovė"), "published_at": published}


def matches(settings, listing):
    """Apply literal phrases to verified text; never infer price or location."""
    text = normalize(listing["title"] + " " + listing["text"])
    if any(normalize(word) in text for word in settings["exclude"]):
        return False
    if settings["include"] and not any(normalize(word) in text for word in settings["include"]):
        return False
    price = listing["price"]
    if price is None:
        if settings["unknown_price"] == "exclude":
            return False
    elif ((settings["min_price"] is not None and price < settings["min_price"])
          or (settings["max_price"] is not None and price > settings["max_price"])):
        return False
    place = normalize(listing["location"])
    if not place:
        return settings["unknown_location"] == "include"
    return not settings["locations"] or any(normalize(value) in place for value in settings["locations"])


def _assessment_view(payload):
    """Derive gross selection from saved prices, without rewriting historic costs."""
    saved = payload.get("assessment")
    if not isinstance(saved, dict):
        return None
    result = dict(saved)
    target = saved.get("target_resale")
    if target is None:
        target = saved.get("resale")
    purchase = payload.get("price")
    reviewed = (saved.get("review_confirmed") is True
                and saved.get("verification") == "owner_reported"
                and saved.get("purchase") == purchase)
    result["target_resale"] = target
    result["gross_difference"] = None
    result["minimum_sale_price"] = None if purchase is None else float(Decimal(str(purchase)) + MIN_CAR_PROFIT)
    result["target_met"] = False
    result["max_purchase_price"] = None
    if target is not None and purchase is not None:
        gross = Decimal(str(target)) - Decimal(str(purchase))
        ceiling = Decimal(str(target)) - MIN_CAR_PROFIT
        result["gross_difference"] = float(gross)
        result["target_met"] = reviewed and gross >= MIN_CAR_PROFIT
        if reviewed and ceiling >= 0:
            result["max_purchase_price"] = float(ceiling)
    return result


def _item(row):
    key, payload, status, revision, created, updated = row
    return {**{field: payload[field] for field in _ITEM_FIELDS}, "id": str(key), "status": status,
            "revision": revision, "first_seen_at": _iso(created), "updated_at": _iso(updated),
            "assessment": _assessment_view(payload)}


_ITEM_SELECT = "SELECT id,payload,status,revision,first_seen_at,updated_at FROM auto_parts_radar_items"


def _archive_assessment(payload, previous, revision, reason):
    """Keep earlier private assessments for audit, never for current selection.

    Observation hashes are computed before adding this private history. An
    exact repeat therefore neither invalidates a review nor duplicates history.
    """
    history = list(previous.get("assessment_history") or [])
    assessment = previous.get("assessment")
    if isinstance(assessment, dict):
        history.append({"source_revision": revision, "reason": reason,
                        "assessment": assessment})
    if history:
        payload["assessment_history"] = history


def ingest(group_id, data):
    """Store one already obtained observation, with no external side effects.

    Used for explicit owner entry, not by any worker. A future adapter must first
    be reviewed and explicitly connected/launched. Exact canonical post identity deduplicates;
    two distinct originals with identical text remain two listings.
    """
    key, payload = _identifier(group_id), _listing(data)
    with store.connection() as conn:
        initialize(conn)
        config = _config(conn, write=True)
        group = conn.execute("SELECT id,name,url,enabled,revision FROM auto_parts_radar_groups WHERE id=%s AND deleted_at IS NULL", (key,)).fetchone()
        if group is None:
            raise RadarNotFound("Grupė nerasta.")
        if not payload["url"].startswith(group[2] + "posts/"):
            raise RadarError("Skelbimo nuoroda nepriklauso pasirinktai grupei.")
        payload["group"] = {"id": key, "name": group[1], "url": group[2]}
        source_key = payload["url"]
        digest = _hash(payload)
        existing = conn.execute("SELECT id,content_hash,payload,revision FROM auto_parts_radar_items WHERE source_key=%s", (source_key,)).fetchone()
        # Disabling a group prevents new observations, but must not prevent
        # the authenticated owner from correcting a previously stored original.
        if not group[3] and not existing:
            return {"accepted": False, "reason": "group_disabled", "duplicate": False, "item": None}
        # Filters gate new discoveries, not corrections to known observations.
        # Otherwise a price rise or changed location leaves stale profit visible.
        in_filter = matches(config[0], payload)
        if not existing and not in_filter:
            return {"accepted": False, "reason": "filtered", "duplicate": False, "item": None}
        search_text = normalize(" ".join((payload["title"], payload["text"], payload["location"], group[1])))
        if existing:
            item_id = existing[0]
            if not hmac.compare_digest(existing[1], digest):
                _archive_assessment(payload, existing[2], existing[3], "source_changed")
                conn.execute("""UPDATE auto_parts_radar_items SET group_id=%s,payload=%s::jsonb,search_text=%s,
                    content_hash=%s,revision=revision+1,updated_at=now() WHERE id=%s""",
                    (key, json.dumps(payload, ensure_ascii=False), search_text, digest, item_id))
                conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        else:
            item_id = uuid.uuid4()
            conn.execute("""INSERT INTO auto_parts_radar_items (id,group_id,source_key,payload,search_text,content_hash)
                VALUES (%s,%s,%s,%s::jsonb,%s,%s)""", (item_id, key, source_key, json.dumps(payload, ensure_ascii=False), search_text, digest))
            conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        item = conn.execute(_ITEM_SELECT + " WHERE id=%s", (item_id,)).fetchone()
        result = {"accepted": True, "duplicate": existing is not None, "item": _item(item)}
        if not group[3]:
            result["reason"] = "updated_disabled_group"
        elif not in_filter:
            result["reason"] = "updated_outside_filters"
        return result


def ingest_portal(data):
    """Owner-entered observation only; never fetch URLs or send notifications."""
    payload = _listing(data, standalone=True)
    url, source_key, label = portal_original(payload["url"])
    payload["group"] = {"id": None, "name": label, "url": url}
    with store.connection() as conn:
        initialize(conn)
        config = _config(conn, write=True)
        existing = conn.execute("SELECT id,content_hash,group_id,payload,revision FROM auto_parts_radar_items WHERE source_key=%s", (source_key,)).fetchone()
        # A manually supplied correction to an existing original must not be
        # discarded just because the corrected price/location is now excluded.
        in_filter = matches(config[0], payload)
        if not existing and not in_filter:
            return {"accepted": False, "reason": "filtered", "duplicate": False, "item": None}
        group_id = None
        group_disabled = False
        if label == "Facebook grupė":
            group_link = url.rsplit("posts/", 1)[0]
            group = conn.execute("SELECT id,name,url,enabled FROM auto_parts_radar_groups WHERE url=%s AND deleted_at IS NULL", (group_link,)).fetchone()
            if group:
                group_disabled = not group[3]
                if group_disabled and not existing:
                    return {"accepted": False, "reason": "group_disabled", "duplicate": False, "item": None}
                group_id = str(group[0])
                payload["group"] = {"id": group_id, "name": group[1], "url": group[2]}
            elif existing and existing[2] is not None:
                # A manual import must not detach a previously recorded group.
                group_id = str(existing[2])
                payload["group"] = existing[3]["group"]
            else:
                payload["group"]["url"] = group_link
        digest = _hash(payload)
        search_text = normalize(" ".join((payload["title"], payload["text"], payload["location"], payload["group"]["name"])))
        if existing:
            item_id = existing[0]
            if not hmac.compare_digest(existing[1], digest):
                _archive_assessment(payload, existing[3], existing[4], "source_changed")
                conn.execute("""UPDATE auto_parts_radar_items SET group_id=%s,payload=%s::jsonb,search_text=%s,
                    content_hash=%s,revision=revision+1,updated_at=now() WHERE id=%s""",
                    (group_id, json.dumps(payload, ensure_ascii=False), search_text, digest, item_id))
                conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        else:
            item_id = uuid.uuid4()
            conn.execute("""INSERT INTO auto_parts_radar_items (id,group_id,source_key,payload,search_text,content_hash)
                VALUES (%s,%s,%s,%s::jsonb,%s,%s)""", (item_id, group_id, source_key, json.dumps(payload, ensure_ascii=False), search_text, digest))
            conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        item = conn.execute(_ITEM_SELECT + " WHERE id=%s", (item_id,)).fetchone()
        result = {"accepted": True, "duplicate": existing is not None, "item": _item(item)}
        if group_disabled:
            result["reason"] = "updated_disabled_group"
        elif not in_filter:
            result["reason"] = "updated_outside_filters"
        return result


def item_filters(query=""):
    if not isinstance(query, str) or len(query) > 4096:
        raise RadarError("Netinkamas radaro filtras.")
    try:
        values = parse_qs(query, keep_blank_values=True, max_num_fields=4)
    except ValueError:
        raise RadarError("Netinkamas radaro filtras.") from None
    if set(values) - {"status", "q", "cursor", "order"} or any(len(value) != 1 for value in values.values()):
        raise RadarError("Netinkamas radaro filtras.")
    status, q, cursor = (values.get(key, [default])[0] for key, default in (("status", "all"), ("q", ""), ("cursor", "")))
    if status not in ("all", "opportunities", *STATUSES):
        raise RadarError("Pasirinkite skelbimų būseną.")
    q = normalize(_text(q, 200, "Skelbimų paieška"))
    order = values.get("order", ["recent"])[0]
    if order not in ("recent", "price"):
        raise RadarError("Pasirinkite tinkamą skelbimų rikiavimą.")
    return {"status": status, "q": q, "cursor": cursor, "order": order}


def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _sign(value):
    from auto_parts_auth import _secret
    return hmac.new(_secret(), _CURSOR_AAD + value, hashlib.sha256).digest()


# Unknown prices sort after the maximum accepted price, never as free cars.
_PRICE_ORDER = "COALESCE((payload->>'price')::numeric,1000001)"
_UNKNOWN_PRICE_ORDER = 1000001


def _filter_signature(options):
    parts = [options["status"], options["q"]]
    if options["order"] == "price":
        parts.append("price")
    if "opportunity_budget" in options:
        parts.append(str(options["opportunity_budget"]))
    return _hash(parts)


def _cursor(options, generation, row):
    key = [_iso(row[4]), str(row[0])]
    if options["order"] == "price":
        amount = row[1]["price"]
        key.append(str(_UNKNOWN_PRICE_ORDER if amount is None else amount))
    raw = json.dumps({"v": 1, "at": int(_now().timestamp()), "f": _filter_signature(options),
                      "g": generation, "k": key}, separators=(",", ":")).encode()
    return _b64(raw) + "." + _b64(_sign(raw))


def _read_cursor(options, generation):
    value = options["cursor"]
    if not value:
        return None
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,1000}\.[A-Za-z0-9_-]{43}", value):
            raise ValueError
        encoded, signature = value.split(".")
        raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        signature = base64.b64decode(signature + "=", altchars=b"-_", validate=True)
        if not hmac.compare_digest(_sign(raw), signature):
            raise ValueError
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {"v", "at", "f", "g", "k"}
                or type(data["v"]) is not int or data["v"] != 1 or type(data["at"]) is not int
                or type(data["g"]) is not int or data["g"] != generation
                or not 0 <= _now().timestamp() - data["at"] <= CURSOR_TTL
                or data["f"] != _filter_signature(options)
                or not isinstance(data["k"], list) or len(data["k"]) != (3 if options["order"] == "price" else 2)
                or not isinstance(data["k"][0], str) or len(data["k"][0]) > 40):
            raise ValueError
        stamp = datetime.fromisoformat(data["k"][0])
        if stamp.tzinfo is None:
            raise ValueError
        key = (stamp, _identifier(data["k"][1]))
        if options["order"] == "price":
            value = data["k"][2]
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,2})?", value):
                raise ValueError
            amount = Decimal(value)
            if not (0 <= amount <= MAX_PRICE or amount == _UNKNOWN_PRICE_ORDER):
                raise ValueError
            return (*key, amount)
        return key
    except (ValueError, TypeError, KeyError, UnicodeError, OverflowError):
        raise RadarError("Skelbimų sąrašas pasikeitė arba nuoroda paseno. Atnaujinkite sąrašą.") from None


def items(query=""):
    options = item_filters(query)
    with store.connection() as conn:
        initialize(conn)
        config = _config(conn)
        if options["status"] == "opportunities":
            # Bind pagination to the effective budget as well as radar revision.
            options["opportunity_budget"] = Decimal(str(_car_budget(config[0], _business_budget(conn)))).quantize(Decimal("0.01"))
        cursor = _read_cursor(options, config[2])
        clauses, params = [], []
        if options["status"] == "all":
            clauses.append("status<>'sold'")
        elif options["status"] == "opportunities":
            clauses.append(_OPPORTUNITY_WHERE)
            params.append(options["opportunity_budget"])
        else:
            clauses.append("status=%s")
            params.append(options["status"])
        if options["q"]:
            clauses.append("strpos(search_text,%s)>0")
            params.append(options["q"])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        total = conn.execute("SELECT count(*) FROM auto_parts_radar_items" + where, params).fetchone()[0]
        order = "first_seen_at DESC,id DESC"
        if options["order"] == "price":
            order = _PRICE_ORDER + " ASC," + order
            if cursor:
                clauses.append(f"({_PRICE_ORDER}>%s OR ({_PRICE_ORDER}=%s AND (first_seen_at,id)<(%s,%s::uuid)))")
                params.extend((cursor[2], cursor[2], cursor[0], cursor[1]))
        elif cursor:
            clauses.append("(first_seen_at,id)<(%s,%s::uuid)")
            params.extend(cursor)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = conn.execute(_ITEM_SELECT + where + " ORDER BY " + order + " LIMIT %s", (*params, PAGE_SIZE + 1)).fetchall()
        has_more = len(rows) > PAGE_SIZE
        rows = rows[:PAGE_SIZE]
        return {"items": [_item(row) for row in rows], "total": total, "has_more": has_more,
                "next_cursor": _cursor(options, config[2], rows[-1]) if has_more else None}


def _reviewed_draft_prices(payload):
    """Expose just private sale suggestions, never the seller's asking price."""
    assessment = payload.get("assessment")
    if (not isinstance(assessment, dict) or assessment.get("review_confirmed") is not True
            or assessment.get("verification") != "owner_reported"):
        return None
    if assessment.get("purchase") != payload.get("price") or payload.get("price") is None:
        return None
    try:
        target = _money(assessment.get("target_resale"))
        quick = _money(assessment.get("resale"))
    except RadarError:
        return None
    if not target:
        return None
    return {"target": target, "quick": quick if quick and quick <= target else None}


def draft_prices(key):
    key = _identifier(key)
    from auto_parts_valuation_queue import initialize as initialize_queue
    with store.connection() as conn:
        initialize(conn)
        initialize_queue(conn)
        source = conn.execute("""SELECT r.payload,r.revision FROM auto_parts_radar_items r
            JOIN auto_parts_valuation_queue q ON q.id=r.id
            WHERE r.id=%s AND r.status NOT IN ('sold','dismissed')
            AND q.upload_intent->>'radar_id'=r.id::text AND q.status='needs_review'
            AND q.rejected_at IS NULL AND q.edit_revision=0 AND q.draft_payload IS NULL
            AND NOT EXISTS (SELECT 1 FROM auto_parts_inventory i WHERE i.id=r.id)""",(key,)).fetchone()
        if not source or not (prices := _reviewed_draft_prices(source[0])):
            return {"suggestion": None}
        return {"suggestion": dict(prices, radar_id=key, radar_revision=source[1])}


def update_item(key, data):
    key = _identifier(key)
    _object(data, ("revision", "status"))
    expected = _revision(data["revision"])
    if data["status"] not in STATUSES:
        raise RadarError("Pasirinkite tinkamą skelbimo būseną.")
    with store.connection() as conn:
        initialize(conn)
        _config(conn, write=True)
        existing = conn.execute(_ITEM_SELECT + " WHERE id=%s", (key,)).fetchone()
        if existing is None:
            raise RadarNotFound("Skelbimas nerastas. Atnaujinkite sąrašą.")
        _check_revision(expected, existing[3])
        if existing[2] == "sold" and data["status"] not in ("sold", "new"):
            raise RadarError("Parduotą skelbimą pirmiausia grąžinkite į naujus.")
        if data["status"] != existing[2]:
            conn.execute("UPDATE auto_parts_radar_items SET status=%s,revision=revision+1,updated_at=now() WHERE id=%s", (data["status"], key))
            conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        return {"item": _item(conn.execute(_ITEM_SELECT + " WHERE id=%s", (key,)).fetchone())}


def assess_item(key, data):
    """Private owner estimate, not independently verified prices or actual profit.

    A changed source observation invalidates the estimate; an exact reimport
    preserves it because the observation hash excludes the assessment.
    """
    key = _identifier(key)
    legacy_fields = {"revision", "resale", "expenses", "evidence_type", "evidence"}
    review_fields = {"cost_breakdown", "comparable_urls", "review_confirmed"}
    price_fields = {"revision", "target_resale", "resale", "evidence_type", "evidence",
                    "comparable_urls", "review_confirmed"}
    if not isinstance(data, dict) or set(data) not in (legacy_fields, legacy_fields | review_fields, price_fields):
        raise RadarError("Patikrinkite vertinimo laukus.")
    price_only = set(data) == price_fields
    expected = _revision(data["revision"])
    resale, expenses = _money(data["resale"]), _money(data.get("expenses"))
    target = _money(data.get("target_resale")) if price_only else resale
    if target is None or (not price_only and expenses is None):
        raise RadarError("Įrašykite siektiną pardavimo kainą.")
    if resale is not None and resale > target:
        raise RadarError("Greito pardavimo orientyras negali viršyti siektinos kainos.")
    if data["evidence_type"] not in ("comparable", "buyer_offer"):
        raise RadarError("Pasirinkite kainos pagrindą.")
    evidence = _text(data["evidence"], 1000, "Kainos pagrindimas", required=True, multiline=True)
    # Older clients may still save arithmetic, but lack the explicit review
    # and cost evidence needed to enter the opportunity filter.
    reviewed = data.get("review_confirmed", False)
    if type(reviewed) is not bool:
        raise RadarError("Patikrinkite vertinimo patvirtinimą.")
    breakdown = data.get("cost_breakdown")
    if breakdown is not None:
        _object(breakdown, CAR_COST_FIELDS)
        breakdown = {field: _money(breakdown[field]) for field in CAR_COST_FIELDS}
        if any(value is None for value in breakdown.values()):
            raise RadarError("Nurodykite kiekvieną išlaidų sumą, įskaitant rezervą.")
        total = sum((Decimal(str(value)) for value in breakdown.values()), Decimal(0))
        if total != Decimal(str(expenses)):
            raise RadarError("Bendra išlaidų suma nesutampa su išlaidų eilutėmis.")
    if not price_only and reviewed and breakdown is None:
        raise RadarError("Patvirtinimui reikia visų išlaidų eilučių ir rezervo.")
    raw_urls = data.get("comparable_urls", [])
    if not isinstance(raw_urls, list) or len(raw_urls) > 5:
        raise RadarError("Pateikite iki penkių originalių palyginamų skelbimų nuorodų.")
    comparable_sources = {}
    for value in raw_urls:
        original, source, _ = portal_original(value)
        comparable_sources.setdefault(source, original)
    if reviewed and data["evidence_type"] == "comparable" and len(comparable_sources) < 2:
        raise RadarError("Patvirtinimui reikia bent dviejų skirtingų originalių palyginamų skelbimų.")
    with store.connection() as conn:
        initialize(conn)
        _config(conn, write=True)
        existing = conn.execute(_ITEM_SELECT + " WHERE id=%s", (key,)).fetchone()
        if existing is None:
            raise RadarNotFound("Skelbimas nerastas.")
        _check_revision(expected, existing[3])
        payload = dict(existing[1])
        purchase = payload["price"]
        if purchase is None or existing[2] == "sold":
            raise RadarError("Vertinti galima tik neparduotą skelbimą su nurodyta kaina.")
        if portal_original(payload["url"])[1] in comparable_sources:
            raise RadarError("Vertinamas skelbimas negali būti savo paties kainos palyginimas.")
        previous = payload.get("assessment") or {}
        if price_only:
            expenses = previous.get("expenses")
            breakdown = previous.get("cost_breakdown")
        # Retain historical cost data; it is not an input to car selection.
        profit = (Decimal(str(resale)) - Decimal(str(expenses)) - Decimal(str(purchase))
                  if resale is not None and expenses is not None else None)
        gross = Decimal(str(target)) - Decimal(str(purchase))
        ceiling = Decimal(str(target)) - MIN_CAR_PROFIT
        assessment = {"purchase": purchase, "resale": resale, "target_resale": target, "expenses": expenses,
                      "estimated_profit": float(profit) if profit is not None else None,
                      "target_met": reviewed and gross >= MIN_CAR_PROFIT,
                      "max_purchase_price": float(ceiling) if reviewed and ceiling >= 0 else None,
                      "evidence_type": data["evidence_type"], "evidence": evidence,
                      "verification": "owner_reported", "review_confirmed": reviewed,
                      "cost_breakdown": breakdown, "comparable_urls": list(comparable_sources.values())}
        if payload.get("assessment") != assessment:
            _archive_assessment(payload, payload, existing[3], "reassessed")
            payload["assessment"] = assessment
            conn.execute("""UPDATE auto_parts_radar_items SET payload=%s::jsonb,
                revision=revision+1,updated_at=now() WHERE id=%s""",
                (json.dumps(payload, ensure_ascii=False), key))
            conn.execute("UPDATE auto_parts_radar_config SET feed_revision=feed_revision+1 WHERE id=1")
        return {"item": _item(conn.execute(_ITEM_SELECT + " WHERE id=%s", (key,)).fetchone())}


def handle(h):
    from auto_parts_api import admin, body, reply
    from auto_parts_origin import valid_origin
    parsed = urlsplit(h.path)
    path = parsed.path
    if path != "/api/radar" and not path.startswith("/api/radar/"):
        return False
    if h.command not in ("GET", "HEAD", "OPTIONS") and not valid_origin(h.headers.get("Origin", "")):
        reply(h, 403, {"error": "Neleistina užklausos kilmė."})
        return True
    if not admin(h):
        reply(h, 401, {"error": "Prisijunkite prie valdymo sistemos."})
        return True
    try:
        group = re.fullmatch(r"/api/radar/groups/([^/]+)(/delete)?", path)
        item = re.fullmatch(r"/api/radar/items/([^/]+)", path)
        assessment = re.fullmatch(r"/api/radar/items/([^/]+)/assessment", path)
        suggestions = re.fullmatch(r"/api/radar/items/([^/]+)/draft-prices", path)
        known = path in ("/api/radar/state", "/api/radar/settings", "/api/radar/groups", "/api/radar/items", "/api/radar/manual", "/api/radar/portal", "/api/radar/monitoring") or group or item or assessment or suggestions
        if not known:
            reply(h, 404, {"error": "Radaro veiksmas nerastas."})
            return True
        if parsed.query and not (path == "/api/radar/items" and h.command == "GET"):
            raise RadarError("Netinkami radaro užklausos parametrai.")
        if h.command == "GET" and path == "/api/radar/state":
            result = state()
        elif h.command == "GET" and path == "/api/radar/items":
            result = items(parsed.query)
        elif h.command == "GET" and suggestions:
            result = draft_prices(suggestions.group(1))
        elif h.command == "POST" and path == "/api/radar/settings":
            result = update_settings(body(h, 32768))
        elif h.command == "POST" and path == "/api/radar/groups":
            result = add_group(body(h, 4096))
        elif h.command == "POST" and group:
            result = (delete_group if group.group(2) else edit_group)(group.group(1), body(h, 4096))
        elif h.command == "POST" and path == "/api/radar/manual":
            data = _object(body(h, 32768), ("group_id", "listing"))
            result = ingest(data["group_id"], data["listing"])
        elif h.command == "POST" and path == "/api/radar/portal":
            result = ingest_portal(body(h, 32768))
        elif h.command == "POST" and assessment:
            result = assess_item(assessment.group(1), body(h, 16384))
        elif h.command == "POST" and item:
            result = update_item(item.group(1), body(h, 2048))
        elif h.command == "POST" and path == "/api/radar/monitoring":
            result = monitoring(body(h, 1024))
        else:
            reply(h, 405, {"error": "Netinkamas užklausos būdas."})
            return True
        reply(h, 200, result)
    except RadarError as exc:
        reply(h, exc.status, {"error": str(exc)})
    except (ValueError, TypeError, KeyError, UnicodeError):
        reply(h, 400, {"error": "Netinkama radaro užklausa."})
    except Exception as exc:
        logging.warning("AUTOVALTA radar unavailable: %s", type(exc).__name__)
        reply(h, 503, {"error": "Radaras laikinai nepasiekiamas. Pabandykite dar kartą."})
    return True
