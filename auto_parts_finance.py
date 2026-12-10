"""Private internal cashbook. Integer cents; inventory sales are derived once, not duplicated."""
from datetime import datetime, date, timezone, timedelta
from zoneinfo import ZoneInfo
from uuid import UUID
from auto_parts_domain import money, month_ago, sale_timestamp, sale_amount_known
import auto_parts_storage as store
import json

CATEGORIES={"purchase":"expense","sale":"income","transport":"income","fuel":"expense","repair":"expense","other_expense":"expense","other_income":"income","item_cost":"expense"}
ACTIVITIES={"parts","cars","transport","general"}
PERIODS=("7d","1m","3m","6m","12m")
LT=ZoneInfo("Europe/Vilnius")

def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_cashbook (
       id uuid PRIMARY KEY, payload jsonb NOT NULL, revision bigint NOT NULL DEFAULT 1,
       created_at timestamptz NOT NULL DEFAULT now())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_cashbook_audit (
       id bigserial PRIMARY KEY, entry_id uuid NOT NULL, revision bigint NOT NULL,
       payload jsonb NOT NULL, changed_at timestamptz NOT NULL DEFAULT now(),
       UNIQUE(entry_id,revision))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_cost_audit (
       id bigserial PRIMARY KEY, item_id uuid NOT NULL, revision bigint NOT NULL,
       payload jsonb NOT NULL, changed_at timestamptz NOT NULL DEFAULT now(),
       UNIQUE(item_id,revision))""")
    # Separate immutable audit for sale facts (not advertising prices).
    if not conn.execute("SELECT to_regclass('auto_parts_sale_audit')").fetchone()[0]:
        conn.execute("SELECT pg_advisory_xact_lock(754320109204)")
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_sale_audit (
            item_id uuid NOT NULL, revision bigint NOT NULL,
            payload jsonb NOT NULL, changed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(item_id,revision))""")

def day(value):
    if not isinstance(value,str): raise ValueError("Invalid date")
    d=date.fromisoformat(value)
    if d.isoformat()!=value or d>datetime.now(LT).date(): raise ValueError("Invalid date")
    return value

def uuid(value):
    if not isinstance(value,str): raise ValueError("Invalid ID")
    return str(UUID(value))

def text(value,maxlen):
    if not isinstance(value,str) or len(value)>maxlen: raise ValueError("Invalid text")
    return value.strip()

def normalize(data):
    category=data["category"]; activity=data["activity"]
    if category not in CATEGORIES or activity not in ACTIVITIES: raise ValueError("Invalid category")
    cents=money(data["amount"])
    if cents<=0: raise ValueError("Positive amount required")
    item_id=uuid(data["item_id"]) if data.get("item_id") else None
    if item_id and category!="item_cost": raise ValueError("Use inventory for linked purchases and sales")
    if category=="item_cost" and not item_id: raise ValueError("Item required")
    if category=="transport" and activity!="transport": raise ValueError("Invalid activity")
    return dict(category=category,activity=activity,amount_cents=cents,date=day(data["date"]),
                note=text(data.get("note",""),500),item_id=item_id,trip=text(data.get("trip",""),120))

def save(data):
    key=uuid(data["id"]); payload=normalize(data); rev=data.get("revision")
    with store.connection() as conn:
        initialize(conn)
        if payload["item_id"]:
            row=conn.execute("SELECT payload FROM auto_parts_inventory WHERE id=%s",(payload["item_id"],)).fetchone()
            if not row: raise ValueError("Unknown item")
            payload["activity"]="cars" if row[0].get("kind")=="car" else "parts"
        if rev is None:
            row=conn.execute("INSERT INTO auto_parts_cashbook(id,payload) VALUES(%s,%s::jsonb) ON CONFLICT DO NOTHING RETURNING revision",(key,json.dumps(payload))).fetchone()
            if not row:
                old=conn.execute("SELECT payload,revision FROM auto_parts_cashbook WHERE id=%s",(key,)).fetchone()
                if old[0]!=payload: raise store.InventoryConflict("Entry already exists")
                return dict(id=key,revision=old[1])
        else:
            if type(rev) is not int or rev<1: raise ValueError("Invalid revision")
            row=conn.execute("UPDATE auto_parts_cashbook SET payload=%s::jsonb,revision=revision+1 WHERE id=%s AND revision=%s RETURNING revision",(json.dumps(payload),key,rev)).fetchone()
            if not row: raise store.InventoryConflict("Entry changed")
        conn.execute("INSERT INTO auto_parts_cashbook_audit(entry_id,revision,payload) VALUES(%s,%s,%s::jsonb)",(key,row[0],json.dumps(payload)))
    return dict(id=key,revision=row[0])

def cost_fields(data):
    kind=data.get("kind","part")
    if kind not in ("car","part"): raise ValueError("Invalid item kind")
    value=data.get("purchase_cost")
    if value is None or value=="": return {"kind":kind}
    return dict(kind=kind,purchase_cost_cents=money(value),purchased_on=day(data["purchased_on"]))

def cost_audit(conn,key,revision,payload):
    initialize(conn)
    fields={k:payload[k] for k in ("kind","purchase_cost_cents","purchased_on") if k in payload}
    conn.execute("INSERT INTO auto_parts_cost_audit(item_id,revision,payload) VALUES(%s,%s,%s::jsonb)",(key,revision,json.dumps(fields)))

def sale_audit(conn,key,revision,payload,previous_price=None,*,correction=False):
    initialize(conn)
    facts=dict(event="correction" if correction else "sale",
               sold_at=payload["sold_at"],actual_price_cents=payload["actual_price_cents"],
               previous_price_cents=previous_price)
    conn.execute("""INSERT INTO auto_parts_sale_audit(item_id,revision,payload)
        VALUES(%s,%s,%s::jsonb)""",(key,revision,json.dumps(facts)))

def sale_history(key):
    key=uuid(key)
    with store.connection() as conn:
        initialize(conn)
        item=conn.execute("SELECT payload FROM auto_parts_inventory WHERE id=%s",(key,)).fetchone()
        if not item or item[0].get("status")!="sold": return None
        rows=conn.execute("""SELECT revision,payload,changed_at FROM auto_parts_sale_audit
            WHERE item_id=%s ORDER BY revision DESC LIMIT 100""",(key,)).fetchall()
        return dict(entries=[dict(p,revision=r,changed_at=t.isoformat()) for r,p,t in rows],
                    actual_price_cents=item[0].get("actual_price_cents"),sold_at=item[0].get("sold_at"))

def purchase_fact(item, now=None):
    """Only dated, nonnegative integer-cent acquisition facts enter the ledger."""
    cents = item.get("purchase_cost_cents")
    raw = item.get("purchased_on")
    if type(cents) is not int or cents < 0 or not isinstance(raw, str):
        return None
    try:
        purchased = date.fromisoformat(raw)
    except ValueError:
        return None
    if purchased.isoformat() != raw:
        return None
    if now is not None and purchased > now.astimezone(LT).date():
        return None
    sold = sale_timestamp(item, now) if item.get("status") == "sold" else None
    if sold is not None and purchased > sold.astimezone(LT).date():
        return None
    return cents, raw

def inventory_entries(items, now=None):
    for x in items:
        activity="cars" if x.get("kind")=="car" else "parts"
        base=dict(item_id=x["id"],activity=activity,note=x["name"],trip="",automatic=True)
        purchase = purchase_fact(x, now)
        if purchase is not None:
            yield dict(base,id="purchase:"+x["id"],category="purchase",amount_cents=purchase[0],date=purchase[1])
        sold = sale_timestamp(x, now) if x.get("status")=="sold" else None
        if sold is not None and sale_amount_known(x):
            yield dict(base,id="sale:"+x["id"],category="sale",amount_cents=x["actual_price_cents"],date=sold.astimezone(LT).date().isoformat())

def report(items,manual,period,now,activity="all"):
    if period not in PERIODS or activity not in ACTIVITIES|{"all"}: raise ValueError("Invalid report filter")
    local=now.astimezone(LT)
    start=(local-timedelta(days=6) if period=="7d" else month_ago(local,{"1m":1,"3m":3,"6m":6,"12m":12}[period])).date().isoformat()
    end=local.date().isoformat()
    # Ledger item expenses use current item classification if a kind was corrected.
    kinds={x["id"]:"cars" if x.get("kind")=="car" else "parts" for x in items}
    manual=[dict(x,activity=kinds.get(x.get("item_id"),x["activity"])) for x in manual]
    entries=[*inventory_entries(items,now),*manual]
    selected=[x for x in entries if start<=x["date"]<=end and (activity=="all" or x["activity"]==activity)]
    selected.sort(key=lambda x:(x["date"],x["id"]),reverse=True)
    income=sum(x["amount_cents"] for x in selected if CATEGORIES[x["category"]]=="income")
    expenses=sum(x["amount_cents"] for x in selected if CATEGORIES[x["category"]]=="expense")
    extra={}
    for x in manual:
        if x["category"]=="item_cost" and x.get("item_id") and x["date"]<=end:
            extra[x["item_id"]]=extra.get(x["item_id"],0)+x["amount_cents"]
    known_margin=known_revenue=sold_cost=stock_cost=missing_sold=missing_stock=sold_count=0
    missing_sale_amount=undated_sales=0
    for x in items:
        if activity!="all" and kinds[x["id"]]!=activity: continue
        purchase=purchase_fact(x,now)
        known=purchase is not None
        cost=(purchase[0] if known else 0)+extra.get(x["id"],0)
        if x.get("status")=="available":
            stock_cost+=cost
            if not known: missing_stock+=1
        elif x.get("status")=="sold":
            sold = sale_timestamp(x,now)
            if sold is None:
                undated_sales+=1
                continue
            sold_day=sold.astimezone(LT).date().isoformat()
            if not start<=sold_day<=end: continue
            sold_count+=1
            if not known: missing_sold+=1
            if not sale_amount_known(x):
                missing_sale_amount+=1
                continue
            if not known: continue
            sold_cost+=cost;known_revenue+=x["actual_price_cents"];known_margin+=x["actual_price_cents"]-cost
    return dict(start=start,end=end,income_cents=income,expenses_cents=expenses,cashflow_cents=income-expenses,
        sold_count=sold_count,sold_known_revenue_cents=known_revenue,sold_known_cost_cents=sold_cost,
        sold_known_margin_cents=known_margin,missing_sold_cost_count=missing_sold,stock_recorded_cost_cents=stock_cost,
        missing_stock_cost_count=missing_stock,missing_sale_amount_count=missing_sale_amount,
        undated_sales_count=undated_sales,entries=selected)

def item_financial_summary(item, manual, now):
    """Private, dated facts for a single item; no estimate is treated as revenue."""
    purchase = purchase_fact(item, now)
    end = now.astimezone(LT).date().isoformat()
    extra = sum(x["amount_cents"] for x in manual
                if x.get("category") == "item_cost" and x.get("item_id") == item["id"]
                and x["date"] <= end)
    acquired = purchase[0] if purchase is not None else None
    total = acquired + extra if acquired is not None else None
    sold = sale_timestamp(item, now) if item.get("status") == "sold" else None
    actual = item["actual_price_cents"] if sold is not None and sale_amount_known(item) else None
    return dict(item_id=item["id"], status=item["status"], revision=item["revision"],
                purchase_cost_cents=acquired, additional_cost_cents=extra,
                total_cost_cents=total, actual_sale_cents=actual,
                margin_cents=actual-total if actual is not None and total is not None else None)


def load_item_financial_summary(key):
    key = uuid(key)
    with store.connection() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        initialize(conn)
        row = conn.execute("SELECT payload,revision FROM auto_parts_inventory WHERE id=%s", (key,)).fetchone()
        if row is None:
            return None
        payload, revision = row
        manual = [p for (p,) in conn.execute(
            "SELECT payload FROM auto_parts_cashbook WHERE payload->>'item_id'=%s AND payload->>'category'='item_cost'",
            (key,)).fetchall()]
        return item_financial_summary(dict(payload,id=key,revision=revision),manual,datetime.now(timezone.utc))


def load_report(period,activity):
    with store.connection() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        initialize(conn)
        rows=conn.execute("SELECT id,payload,revision FROM auto_parts_inventory").fetchall()
        items=[dict(p,id=str(k),revision=r) for k,p,r in rows]
        manual=[dict(p,id=str(k),revision=r,automatic=False) for k,p,r in conn.execute("SELECT id,payload,revision FROM auto_parts_cashbook").fetchall()]
        return report(items,manual,period,datetime.now(timezone.utc),activity)
