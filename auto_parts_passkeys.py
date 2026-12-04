"""WebAuthn administrator credentials; no anonymous enrollment."""
import hashlib
import hmac
import json
import secrets
import time
from base64 import urlsafe_b64encode, urlsafe_b64decode
import auto_parts_auth as auth
import auto_parts_storage as store
from auto_parts_origin import public_origin, rp_id

RP_ID = rp_id()
ORIGIN = public_origin()
USER_ID = b"tazeris-auto-parts-admin"
CHALLENGE_TTL = 300

def b64(data):
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

def unb64(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 8192:
        raise ValueError("Invalid encoding")
    raw = urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if b64(raw) != value:
        raise ValueError("Invalid encoding")
    return raw

def challenge_token(purpose, binding):
    challenge = secrets.token_bytes(32)
    payload = b64(json.dumps([purpose, binding, int(time.time()) + CHALLENGE_TTL, b64(challenge)], separators=(",", ":")).encode())
    signature = hmac.new(auth._secret(), b"passkey-v1:" + payload.encode(), hashlib.sha256).hexdigest()
    return challenge, payload + "." + signature

def verify_token(token, purpose, binding):
    if not isinstance(token, str) or len(token) > 1024:
        raise ValueError("Invalid challenge")
    try:
        payload, signature = token.split(".")
        expected = hmac.new(auth._secret(), b"passkey-v1:" + payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("Invalid challenge")
        actual, owner, expires, encoded = json.loads(unb64(payload))
        if actual != purpose or owner != binding or not int(time.time()) < expires <= int(time.time()) + CHALLENGE_TTL:
            raise ValueError("Expired or invalid challenge")
        challenge = unb64(encoded)
        if len(challenge) != 32:
            raise ValueError("Invalid challenge")
        return challenge
    except (ValueError, TypeError, UnicodeError, OverflowError) as exc:
        raise ValueError("Invalid challenge") from exc

def initialize(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_passkeys (
        credential_id bytea PRIMARY KEY, public_key bytea NOT NULL,
        sign_count bigint NOT NULL CHECK(sign_count >= 0),
        created_at timestamptz NOT NULL DEFAULT now())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auto_parts_passkey_used_challenges (
        challenge_hash text PRIMARY KEY, expires_at timestamptz NOT NULL)""")

def consume(conn, challenge):
    conn.execute("DELETE FROM auto_parts_passkey_used_challenges WHERE expires_at <= now()")
    row = conn.execute("""INSERT INTO auto_parts_passkey_used_challenges
        (challenge_hash,expires_at) VALUES (%s,now()+interval '5 minutes')
        ON CONFLICT DO NOTHING RETURNING challenge_hash""",
        (hashlib.sha256(challenge).hexdigest(),)).fetchone()
    if row is None:
        raise ValueError("Challenge already used")

def registration_options(binding):
    if not binding:
        raise ValueError("Admin session required")
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement, PublicKeyCredentialDescriptor
    with store.connection() as conn:
        initialize(conn)
        rows = conn.execute("SELECT credential_id FROM auto_parts_passkeys").fetchall()
    challenge, token = challenge_token("register", binding)
    options = generate_registration_options(
        rp_id=RP_ID, rp_name="AUTOVALTA", user_id=USER_ID,
        user_name="administrator", user_display_name="AUTOVALTA administratorius",
        challenge=challenge, timeout=60000,
        exclude_credentials=[PublicKeyCredentialDescriptor(id=bytes(row[0])) for row in rows],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED))
    return {"options": json.loads(options_to_json(options)), "token": token}

def register(data, binding):
    if not binding:
        raise ValueError("Admin session required")
    from webauthn import verify_registration_response
    challenge = verify_token(data["token"], "register", binding)
    result = verify_registration_response(credential=data["credential"],
        expected_challenge=challenge, expected_rp_id=RP_ID,
        expected_origin=ORIGIN, require_user_verification=True)
    with store.connection() as conn:
        initialize(conn)
        consume(conn, challenge)
        row = conn.execute("""INSERT INTO auto_parts_passkeys
            (credential_id,public_key,sign_count) VALUES (%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING credential_id""",
            (result.credential_id, result.credential_public_key, result.sign_count)).fetchone()
        if row is None:
            raise ValueError("Credential already registered")

def authentication_options():
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import UserVerificationRequirement
    challenge, token = challenge_token("authenticate", "")
    options = generate_authentication_options(rp_id=RP_ID, challenge=challenge,
        timeout=60000, user_verification=UserVerificationRequirement.REQUIRED)
    return {"options": json.loads(options_to_json(options)), "token": token}

def authenticate(data):
    from webauthn import verify_authentication_response
    challenge = verify_token(data["token"], "authenticate", "")
    credential = data["credential"]
    credential_id = unb64(credential["id"])
    user_handle = credential["response"].get("userHandle")
    if user_handle is not None and unb64(user_handle) != USER_ID:
        raise ValueError("Invalid user")
    with store.connection() as conn:
        initialize(conn)
        row = conn.execute("""SELECT public_key,sign_count FROM auto_parts_passkeys
            WHERE credential_id=%s FOR UPDATE""", (credential_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown credential")
        result = verify_authentication_response(credential=credential,
            expected_challenge=challenge, expected_rp_id=RP_ID,
            expected_origin=ORIGIN, credential_public_key=bytes(row[0]),
            credential_current_sign_count=row[1], require_user_verification=True)
        consume(conn, challenge)
        conn.execute("UPDATE auto_parts_passkeys SET sign_count=%s WHERE credential_id=%s",
            (result.new_sign_count, credential_id))
