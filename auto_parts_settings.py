"""Private business configuration. Storing plans never authorizes publication."""
from copy import deepcopy
from auto_parts_domain import money
import auto_parts_storage as store
import json
import re

DEFAULTS={"name":"AUTOVALTA","phone":"","territory":"","purchase_budget_cents":100000,
          "services":{"buy":True,"transport":False,"parts":True}}
SERVICES=frozenset(DEFAULTS["services"])

def clean_text(value,limit):
    if not isinstance(value,str) or len(value)>limit or any(ord(c)<32 for c in value):
        raise ValueError("Invalid configuration text")
    return value.strip()

def validate(data):
    if not isinstance(data,dict) or set(data)!={"name","phone","territory","purchase_budget","services","revision"}:
        raise ValueError("Invalid configuration fields")
    name=clean_text(data["name"],80)
    if not name: raise ValueError("Name required")
    phone=clean_text(data["phone"],32)
    if phone and not re.fullmatch(r"\+[1-9][0-9]{6,14}",phone):
        raise ValueError("Use international phone format")
    services=data["services"]
    if not isinstance(services,dict) or set(services)!=SERVICES or any(type(v) is not bool for v in services.values()):
        raise ValueError("Invalid services")
    if type(data["purchase_budget"]) is bool: raise ValueError("Invalid budget")
    budget=money(data["purchase_budget"])
    if type(data["revision"]) is not int or data["revision"]<0: raise ValueError("Invalid revision")
    return {"name":name,"phone":phone,"territory":clean_text(data["territory"],300),
            "purchase_budget_cents":budget,"services":dict(services)}

def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_business_settings (
        singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
        payload jsonb NOT NULL, revision bigint NOT NULL CHECK (revision>0),
        updated_at timestamptz NOT NULL DEFAULT now())""")

def read():
    with store.connection() as conn:
        initialize(conn)
        row=conn.execute("SELECT payload,revision FROM auto_parts_business_settings WHERE singleton").fetchone()
        payload,revision=row if row else (deepcopy(DEFAULTS),0)
        return dict(payload,revision=revision,public_launch=False,external_advertising=False)

def save(data):
    payload=validate(data)
    expected=data["revision"]
    with store.connection() as conn:
        initialize(conn)
        if expected==0:
            row=conn.execute("""INSERT INTO auto_parts_business_settings (singleton,payload,revision)
                VALUES (true,%s::jsonb,1) ON CONFLICT DO NOTHING RETURNING revision""",
                (json.dumps(payload),)).fetchone()
        else:
            row=conn.execute("""UPDATE auto_parts_business_settings SET payload=%s::jsonb,
                revision=revision+1,updated_at=now() WHERE singleton AND revision=%s RETURNING revision""",
                (json.dumps(payload),expected)).fetchone()
        if row is None: raise store.InventoryConflict("Stale settings")
        return dict(payload,revision=row[0],public_launch=False,external_advertising=False)
