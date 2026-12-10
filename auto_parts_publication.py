"""Safe outbound listing ledger. No unsupported platform posting is performed.

A connector must be explicitly registered and tested before any publish/update/close.
The ledger uses the existing durable PostgreSQL database, never local files.
"""
from datetime import datetime, timezone

SUPPORTED_ACTIONS = ("publish", "update", "close")
PLATFORMS = ("skelbiu_lt", "facebook_marketplace")
# Additional owner-linked portals are manual-only, not publication destinations.
MANUAL_PLATFORMS = ("autoplius_lt", "autogidas_lt")
LISTING_PLATFORMS = PLATFORMS + MANUAL_PLATFORMS
# Neither platform is enabled without a documented authorized write integration.
ENABLED_CONNECTORS = frozenset()


class PurchaseListingConflict(ValueError):
    """The seller's original radar listing is not our own sales listing."""

def validate_job(platform, action, quick_price_cents):
    if platform not in LISTING_PLATFORMS:
        raise ValueError("Unknown platform")
    if action not in SUPPORTED_ACTIONS:
        raise ValueError("Unknown action")
    if (type(quick_price_cents) is not int or quick_price_cents < 0
            or (action in ("publish", "update") and quick_price_cents == 0)):
        raise ValueError("Invalid quick sale price")
    if platform not in ENABLED_CONNECTORS:
        raise RuntimeError("Authorized connector not configured or verified")
    return True

def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_external_listings (
        inventory_id uuid NOT NULL REFERENCES auto_parts_inventory(id),
        platform text NOT NULL,
        external_id text,
        external_url text,
        status text NOT NULL DEFAULT 'not_connected',
        last_price_cents bigint,
        last_error text,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (inventory_id, platform),
        CONSTRAINT auto_parts_external_listings_platform_v2_check
            CHECK (platform IN ('skelbiu_lt','facebook_marketplace','autoplius_lt','autogidas_lt'))
    )""")
    # Existing deployments have the original automatically named CHECK.
    # Preserve all rows and only widen the allowed portal names. Serialize
    # the one-time schema change, then recheck after acquiring the lock.
    conn.execute("""DO $migration$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_constraint
                WHERE conrelid='auto_parts_external_listings'::regclass
                  AND conname='auto_parts_external_listings_platform_check') THEN
                PERFORM pg_advisory_xact_lock(hashtext('autovalta:listing-platform-v2')::bigint);
                IF EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conrelid='auto_parts_external_listings'::regclass
                      AND conname='auto_parts_external_listings_platform_check') THEN
                    ALTER TABLE auto_parts_external_listings
                        ADD CONSTRAINT auto_parts_external_listings_platform_v2_check
                        CHECK (platform IN ('skelbiu_lt','facebook_marketplace','autoplius_lt','autogidas_lt'));
                    ALTER TABLE auto_parts_external_listings
                        DROP CONSTRAINT auto_parts_external_listings_platform_check;
                END IF;
            END IF;
        END $migration$""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_listing_jobs (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        inventory_id uuid NOT NULL REFERENCES auto_parts_inventory(id),
        platform text NOT NULL,
        action text NOT NULL,
        price_cents bigint NOT NULL,
        status text NOT NULL DEFAULT 'blocked',
        attempts integer NOT NULL DEFAULT 0,
        last_error text,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (inventory_id, platform, action, price_cents),
        CHECK (action IN ('publish','update','close'))
    )""")

def record_blocked(conn, inventory_id, platform, action, quick_price_cents):
    """Record intent for administrator visibility; never pretend it was posted."""
    if platform not in LISTING_PLATFORMS or action not in SUPPORTED_ACTIONS:
        raise ValueError("Invalid platform/action")
    if (type(quick_price_cents) is not int or quick_price_cents < 0
            or (action in ("publish", "update") and quick_price_cents == 0)):
        raise ValueError("Invalid price")
    initialize(conn)
    conn.execute("""INSERT INTO auto_parts_listing_jobs
        (inventory_id,platform,action,price_cents,status,last_error)
        VALUES (%s,%s,%s,%s,'blocked','No authorized verified connector')
        ON CONFLICT (inventory_id,platform,action,price_cents)
        DO UPDATE SET status='blocked',last_error='No authorized verified connector'
        WHERE auto_parts_listing_jobs.status='superseded'
          AND EXCLUDED.action='update'""",
        (inventory_id,platform,action,quick_price_cents))

def record_sale_closures(conn, inventory_id):
    """Queue blocked closure intents only for existing external listings.

    This does NOT claim that an external listing was closed.
    """
    initialize(conn)
    # Closure is tied to the linked listing, not the last observed price.
    # Sale and owner observations already lock the same inventory row.
    # Preserve earlier closure intentions even when an owner corrects the
    # observed external price after sale; do not generate another close job.
    rows = conn.execute("""SELECT l.platform, COALESCE(l.last_price_cents,0)
        FROM auto_parts_external_listings l
        WHERE l.inventory_id=%s AND l.external_id IS NOT NULL
          AND l.status NOT IN ('closed','confirmed_closed')
          AND NOT EXISTS (
            SELECT 1 FROM auto_parts_listing_jobs j
            WHERE j.inventory_id=l.inventory_id AND j.platform=l.platform
              AND j.action='close')""",
        (inventory_id,)).fetchall()
    for platform, price in rows:
        record_blocked(conn, inventory_id, platform, "close", int(price))
    return len(rows)


def listing_status(conn, inventory_id):
    """Read-only administrative view of external publication and closure state.

    A queued or blocked closure must never be presented as a confirmed closure.
    """
    initialize(conn)
    listings = conn.execute("""SELECT platform, external_id, external_url, status,
        last_price_cents, last_error, updated_at
        FROM auto_parts_external_listings WHERE inventory_id=%s ORDER BY platform""",
        (inventory_id,)).fetchall()
    jobs = conn.execute("""SELECT platform, action, price_cents, status, attempts,
        last_error, created_at FROM auto_parts_listing_jobs
        WHERE inventory_id=%s ORDER BY created_at DESC, id DESC LIMIT 100""",
        (inventory_id,)).fetchall()
    return {
        "listings": [dict(platform=p, external_id=eid, external_url=url,
            status=status, last_price_cents=price, last_error=error,
            updated_at=updated.isoformat() if updated else None)
            for p,eid,url,status,price,error,updated in listings],
        "jobs": [dict(platform=p, action=a, price_cents=price,
            status=status, attempts=attempts, last_error=error,
            created_at=created.isoformat() if created else None)
            for p,a,price,status,attempts,error,created in jobs],
        "connectors": {platform: ("enabled" if platform in ENABLED_CONNECTORS
            else "not_connected") for platform in LISTING_PLATFORMS},
    }

def record_price_update_intents(conn, inventory_id, quick_price_cents):
    """Record blocked update requests for existing external listings.

    No platform request is sent unless an authorized connector is added later.
    Only the inventory quick-sale price is used.
    """
    if type(quick_price_cents) is not int or quick_price_cents <= 0:
        raise ValueError("Invalid quick sale price")
    initialize(conn)
    # A linked listing may already have the desired price, or no longer be
    # active. Preserve obsolete intentions for audit, but do not leave them
    # actionable even when their price equals the current warehouse price.
    conn.execute("""UPDATE auto_parts_listing_jobs j
        SET status='superseded',last_error='No longer requires this price update'
        WHERE j.inventory_id=%s AND j.action='update' AND j.status='blocked'
          AND (j.price_cents<>%s OR NOT EXISTS (
            SELECT 1 FROM auto_parts_external_listings l
            WHERE l.inventory_id=j.inventory_id AND l.platform=j.platform
              AND l.external_id IS NOT NULL AND l.status IN ('active','published','owner_reported_active')
              AND l.last_price_cents IS DISTINCT FROM j.price_cents))""",
        (inventory_id,quick_price_cents))
    rows = conn.execute("""SELECT platform FROM auto_parts_external_listings
        WHERE inventory_id=%s AND external_id IS NOT NULL
          AND status IN ('active','published','owner_reported_active')
          AND last_price_cents IS DISTINCT FROM %s""",
        (inventory_id, quick_price_cents)).fetchall()
    for (platform,) in rows:
        record_blocked(conn, inventory_id, platform, "update", quick_price_cents)
    return len(rows)


def refresh_unpublished_intents(conn, inventory_id, quick_price_cents):
    """Keep disconnected publish intentions current, without making remote calls.

    Preserve the audit trail and never requeue completed or in-flight jobs.
    Reverting to an earlier price reactivates only a previously superseded intent.
    """
    if type(quick_price_cents) is not int or quick_price_cents <= 0:
        raise ValueError("Invalid quick sale price")
    initialize(conn)
    conn.execute("""UPDATE auto_parts_listing_jobs
        SET status='superseded',last_error='Replaced by current warehouse price'
        WHERE inventory_id=%s AND action IN ('publish','update')
          AND status='blocked' AND price_cents<>%s""",
        (inventory_id, quick_price_cents))
    # A linked external ID means a second publish is unnecessary even if
    # the price has not changed. Keep the historical intention, not a duplicate.
    conn.execute("""UPDATE auto_parts_listing_jobs j
        SET status='superseded',last_error='External listing already linked'
        WHERE j.inventory_id=%s AND j.action='publish' AND j.status='blocked'
          AND EXISTS (SELECT 1 FROM auto_parts_external_listings l
            WHERE l.inventory_id=j.inventory_id AND l.platform=j.platform
              AND l.external_id IS NOT NULL)""",(inventory_id,))
    for platform in PLATFORMS:
        # Do not publish a second listing for an existing external ID.
        row=conn.execute("""SELECT 1 FROM auto_parts_external_listings
            WHERE inventory_id=%s AND platform=%s AND external_id IS NOT NULL""",
            (inventory_id,platform)).fetchone()
        if row is not None:
            continue
        conn.execute("""INSERT INTO auto_parts_listing_jobs
            (inventory_id,platform,action,price_cents,status,last_error)
            VALUES (%s,%s,'publish',%s,'blocked','No authorized verified connector')
            ON CONFLICT (inventory_id,platform,action,price_cents)
            DO UPDATE SET status='blocked',last_error='No authorized verified connector'
            WHERE auto_parts_listing_jobs.status='superseded'""",
            (inventory_id,platform,quick_price_cents))


def cancel_unsent_intents(conn, inventory_id):
    """Sold inventory must never be published or repriced from a stale queue."""
    initialize(conn)
    conn.execute("""UPDATE auto_parts_listing_jobs
        SET status='cancelled',last_error='Inventory sold before publication'
        WHERE inventory_id=%s AND action IN ('publish','update')
          AND status IN ('blocked','superseded')""", (inventory_id,))


def record_manual_observation(inventory_id, data):
    """Private owner observations, never a remote publish or closure response.

    The warehouse revision fences stale forms. Lock the inventory first, just
    like price and sale transitions. A manually reported closure is NOT a
    confirmed channel closure; its blocked close intention remains visible.
    """
    import auto_parts_storage as store
    from auto_parts_domain import money
    from auto_parts_radar import portal_original

    if not isinstance(data, dict) or data.get("confirm") is not True:
        raise ValueError("Explicit owner confirmation required")
    action = data.get("action")
    fields = {"action", "confirm", "revision"}
    if action == "link":
        fields |= {"url", "price"}
    elif action == "report_closed":
        fields |= {"platform", "external_id"}
    else:
        raise ValueError("Invalid manual observation")
    if set(data) != fields or type(data["revision"]) is not int or data["revision"] < 1:
        raise ValueError("Invalid observation fields")
    if action == "link":
        url, source_key, label = portal_original(data["url"])
        platform = {"Skelbiu.lt": "skelbiu_lt", "Facebook Marketplace": "facebook_marketplace",
                    "Autoplius.lt": "autoplius_lt", "Autogidas.lt": "autogidas_lt"}.get(label)
        if platform is None:
            raise ValueError("Unsupported manual listing platform")
        external_id = source_key.rsplit(":", 1)[-1]
        if isinstance(data["price"], bool):
            raise ValueError("Invalid observed price")
        price = money(data["price"])
        if price <= 0:
            raise ValueError("Invalid observed price")
    else:
        platform, external_id = data["platform"], data["external_id"]
        if platform not in LISTING_PLATFORMS or not isinstance(external_id, str) or not external_id.isascii() or not external_id.isdigit() or not 5 <= len(external_id) <= 30:
            raise ValueError("Invalid listing identity")

    with store.connection() as conn:
        item = conn.execute("SELECT payload,revision FROM auto_parts_inventory WHERE id=%s FOR UPDATE",
                            (inventory_id,)).fetchone()
        if item is None:
            return None
        payload, revision = item
        if revision != data["revision"] or payload.get("kind") != "car" or payload.get("status") not in ("available", "sold"):
            raise store.InventoryConflict("Inventory changed")
        if action == "link":
            # Never mistake an original seller's listing for our own advert,
            # even if the owner opened a different car's inventory card.
            # Compare stable source identity, not mutable titles/tracking URLs.
            from auto_parts_radar import initialize as initialize_radar
            initialize_radar(conn)
            if payload.get("radar_source_id"):
                source = conn.execute("SELECT source_key FROM auto_parts_radar_items WHERE id=%s",
                                      (payload["radar_source_id"],)).fetchone()
                if source is None or source[0] == source_key:
                    raise PurchaseListingConflict("Susiekite tik savo pardavimo skelbimą, ne automobilio pirkimo šaltinį.")
            purchased_source = conn.execute("""SELECT 1 FROM auto_parts_radar_items r
                JOIN auto_parts_inventory i ON i.payload->>'radar_source_id'=r.id::text
                WHERE r.source_key=%s LIMIT 1""", (source_key,)).fetchone()
            if purchased_source:
                raise PurchaseListingConflict("Ši nuoroda yra kito sandėlio automobilio pirkimo šaltinis, ne jūsų pardavimo skelbimas.")
        initialize(conn)
        # Serialize attempts to assign the same original to different cars.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)", ("autovalta:listing:" + platform + ":" + external_id,))
        duplicate = conn.execute("""SELECT 1 FROM auto_parts_external_listings
            WHERE platform=%s AND external_id=%s AND inventory_id<>%s""",
            (platform, external_id, inventory_id)).fetchone()
        if duplicate:
            raise store.InventoryConflict("External listing already linked")
        existing = conn.execute("""SELECT external_id,external_url,status,last_price_cents
            FROM auto_parts_external_listings WHERE inventory_id=%s AND platform=%s FOR UPDATE""",
            (inventory_id, platform)).fetchone()
        if action == "link":
            allowed_states = ("owner_reported_active", "owner_reported_closed") if payload["status"] == "sold" else ("owner_reported_active",)
            if existing and (existing[0] != external_id or existing[2] not in allowed_states):
                raise store.InventoryConflict("Existing listing cannot be overwritten")
            if existing is None:
                conn.execute("""INSERT INTO auto_parts_external_listings
                    (inventory_id,platform,external_id,external_url,status,last_price_cents)
                    VALUES (%s,%s,%s,%s,'owner_reported_active',%s)""",
                    (inventory_id,platform,external_id,url,price))
            elif existing[1] != url or existing[3] != price or existing[2] == "owner_reported_closed":
                # A fresh explicit owner observation can correct a mistaken
                # manual closure; confirmed provider closures stay immutable.
                conn.execute("""UPDATE auto_parts_external_listings
                    SET external_url=%s,last_price_cents=%s,status='owner_reported_active',updated_at=now()
                    WHERE inventory_id=%s AND platform=%s""",
                    (url,price,inventory_id,platform))
            if payload["status"] == "available":
                quick = money(payload["quick"])
                refresh_unpublished_intents(conn, inventory_id, quick)
                record_price_update_intents(conn, inventory_id, quick)
            else:
                cancel_unsent_intents(conn, inventory_id)
                record_sale_closures(conn, inventory_id)
        else:
            if payload["status"] != "sold" or not existing or existing[0] != external_id or existing[2] not in ("owner_reported_active", "owner_reported_closed"):
                raise store.InventoryConflict("No matching sold manual listing")
            if existing[2] == "owner_reported_active":
                cancel_unsent_intents(conn, inventory_id)
                record_sale_closures(conn, inventory_id)
                conn.execute("""UPDATE auto_parts_external_listings
                    SET status='owner_reported_closed',updated_at=now()
                    WHERE inventory_id=%s AND platform=%s""", (inventory_id,platform))
        return listing_status(conn, inventory_id)
