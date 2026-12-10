"""Private business configuration. Storing plans never authorizes publication."""
from copy import deepcopy
from auto_parts_domain import money
import auto_parts_storage as store
import json
import re

DEFAULTS={"name":"AUTOVALTA","phone":"","email":"","operator_name":"","territory":"","purchase_budget_cents":100000,"transport_details":"",
          "buy_details":"","pickup_details":"","delivery_details":"","payment_details":"",
          "services":{"buy":True,"transport":False,"parts":True},
          "advertising_plan":{"buy":True,"transport":False}}
SERVICES=frozenset(DEFAULTS["services"])
CUSTOMER_TEXT_FIELDS=frozenset(("buy_details","pickup_details","delivery_details","payment_details"))

def clean_text(value,limit):
    if not isinstance(value,str) or len(value)>limit or any(ord(c)<32 for c in value):
        raise ValueError("Invalid configuration text")
    return value.strip()

def customer_text(value):
    """Plain customer information; allow paragraphs, never hidden controls."""
    if not isinstance(value,str):
        raise ValueError("Invalid customer information")
    value=value.replace("\r\n","\n").replace("\r","\n")
    if len(value)>1000 or any((ord(c)<32 and c!="\n") or ord(c)==127 for c in value):
        raise ValueError("Invalid customer information")
    return value.strip()

def validate(data):
    required={"name","phone","territory","purchase_budget","services","revision"}
    if not isinstance(data,dict) or not required.issubset(data) or set(data)-required-{"transport_details","email","operator_name","advertising_plan"}-CUSTOMER_TEXT_FIELDS:
        raise ValueError("Invalid configuration fields")
    name=clean_text(data["name"],80)
    if not name: raise ValueError("Name required")
    from auto_parts_inquiries import phone_number, email_address
    phone=phone_number(clean_text(data["phone"],32))
    services=data["services"]
    if not isinstance(services,dict) or set(services)!=SERVICES or any(type(v) is not bool for v in services.values()):
        raise ValueError("Invalid services")
    if type(data["purchase_budget"]) is bool: raise ValueError("Invalid budget")
    budget=money(data["purchase_budget"])
    if type(data["revision"]) is not int or data["revision"]<0: raise ValueError("Invalid revision")
    result={"name":name,"phone":phone,"territory":clean_text(data["territory"],300),
            "purchase_budget_cents":budget,"services":dict(services)}
    if "advertising_plan" in data:
        plan=data["advertising_plan"]
        if not isinstance(plan,dict) or set(plan)!={"buy","transport"} or any(type(v) is not bool for v in plan.values()):
            raise ValueError("Invalid advertising plan")
        result["advertising_plan"]=dict(plan)
    if "transport_details" in data:
        result["transport_details"]=clean_text(data["transport_details"],500)
    if "email" in data:
        email=email_address(clean_text(data["email"],254))
        result["email"]=email
    if "operator_name" in data:
        result["operator_name"]=clean_text(data["operator_name"],160)
    for field in CUSTOMER_TEXT_FIELDS:
        if field in data:
            result[field]=customer_text(data[field])
    return result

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
        return dict({**deepcopy(DEFAULTS),**payload},revision=revision,public_launch=False,external_advertising=False)

def save(data):
    payload=validate(data)
    expected=data["revision"]
    with store.connection() as conn:
        initialize(conn)
        if expected==0:
            row=conn.execute("""INSERT INTO auto_parts_business_settings (singleton,payload,revision)
                VALUES (true,%s::jsonb,1) ON CONFLICT DO NOTHING RETURNING payload,revision""",
                (json.dumps({**deepcopy(DEFAULTS),**payload}),)).fetchone()
        else:
            row=conn.execute("""UPDATE auto_parts_business_settings SET payload=payload || %s::jsonb,
                revision=revision+1,updated_at=now() WHERE singleton AND revision=%s RETURNING payload,revision""",
                (json.dumps(payload),expected)).fetchone()
        if row is None: raise store.InventoryConflict("Stale settings")
        return dict({**deepcopy(DEFAULTS),**row[0]},revision=row[1],public_launch=False,external_advertising=False)


# One-time, deployment-authorized contact update. The actual number stays in
# Render's environment and the durable settings row, never in source control.
CONTACT_IMPORT_KEY = "AUTO_PARTS_CONFIRMED_PHONE_IMPORT"
_CONTACT_IMPORT_ID = "confirmed-business-phone-v1"

def import_confirmed_phone():
    import os
    from auto_parts_inquiries import phone_number
    raw = os.getenv(CONTACT_IMPORT_KEY)
    if not raw:
        return "not_configured"
    # This operation is for a private deployment only, not a launch action.
    if os.getenv("AUTO_PARTS_WEBSITE_PUBLIC") == "1":
        return "blocked_public"
    phone = phone_number(raw)
    if not re.fullmatch(r"\+3706[0-9]{7}", phone) or phone == "+37060000000":
        raise ValueError("Invalid confirmed business mobile")
    with store.connection() as conn:
        initialize(conn)
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_settings_imports (
            id text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
        marker = conn.execute("""INSERT INTO auto_parts_settings_imports (id)
            VALUES (%s) ON CONFLICT DO NOTHING RETURNING id""", (_CONTACT_IMPORT_ID,)).fetchone()
        if marker is None:
            return "already_applied"
        # Serialize against normal settings saves; preserve every unrelated key.
        conn.execute("""INSERT INTO auto_parts_business_settings (singleton,payload,revision)
            VALUES (true,%s::jsonb,1)
            ON CONFLICT (singleton) DO UPDATE SET
              payload=auto_parts_business_settings.payload || jsonb_build_object('phone',%s::text),
              revision=auto_parts_business_settings.revision+1,updated_at=now()
            WHERE auto_parts_business_settings.payload->>'phone' IS DISTINCT FROM %s""",
            (json.dumps({**deepcopy(DEFAULTS),"phone":phone}), phone, phone))
    return "applied"

def verify_confirmed_phone():
    """Read back central settings and the website's contact projection, no phone in logs."""
    import os
    from auto_parts_inquiries import phone_number
    from auto_parts_website import _contacts, public_enabled
    raw = os.getenv(CONTACT_IMPORT_KEY)
    if not raw:
        return False
    expected = phone_number(raw)
    current = read()
    return current["phone"] == expected and _contacts(current)[0] == expected and not public_enabled(current)


# Independent, one-time owner-authorized email import. No real address in Git.
EMAIL_IMPORT_KEY = "AUTO_PARTS_CONFIRMED_EMAIL_IMPORT"
_EMAIL_IMPORT_ID = "confirmed-business-email-v1"

def _confirmed_email(raw):
    from auto_parts_inquiries import email_address
    email = email_address(raw)
    if not email:
        raise ValueError("Invalid confirmed business email")
    domain = email.rsplit("@", 1)[1]
    if domain in ("example.com", "example.org", "example.net") or domain.endswith((".example", ".invalid", ".test")):
        raise ValueError("Invalid confirmed business email")
    return email

def import_confirmed_email():
    import os
    raw = os.getenv(EMAIL_IMPORT_KEY)
    if not raw:
        return "not_configured"
    if os.getenv("AUTO_PARTS_WEBSITE_PUBLIC") == "1":
        return "blocked_public"
    email = _confirmed_email(raw)
    with store.connection() as conn:
        initialize(conn)
        conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_settings_imports (
            id text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
        marker = conn.execute("""INSERT INTO auto_parts_settings_imports (id)
            VALUES (%s) ON CONFLICT DO NOTHING RETURNING id""", (_EMAIL_IMPORT_ID,)).fetchone()
        if marker is None:
            return "already_applied"
        conn.execute("""INSERT INTO auto_parts_business_settings (singleton,payload,revision)
            VALUES (true,%s::jsonb,1)
            ON CONFLICT (singleton) DO UPDATE SET
              payload=auto_parts_business_settings.payload || jsonb_build_object('email',%s::text),
              revision=auto_parts_business_settings.revision+1,updated_at=now()
            WHERE auto_parts_business_settings.payload->>'email' IS DISTINCT FROM %s""",
            (json.dumps({**deepcopy(DEFAULTS),"email":email}), email, email))
    return "applied"

def verify_confirmed_email():
    import os
    from auto_parts_website import _contacts, public_enabled
    raw = os.getenv(EMAIL_IMPORT_KEY)
    if not raw:
        return False
    expected = _confirmed_email(raw)
    current = read()
    return current["email"] == expected and _contacts(current)[1] == expected and not public_enabled(current)
