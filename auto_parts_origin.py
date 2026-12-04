"""Explicit origin configuration for moving the same application to a new host.

Never derive trusted origins from the Host or forwarded request headers.
The legacy origin stays the default so existing sessions and passkeys keep working.
"""
import os
from urllib.parse import urlsplit

DEFAULT_ORIGIN = "https://tazeris-auto-parts.onrender.com"


def normalize_origin(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Invalid application origin")
    parsed = urlsplit(value)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/") or not parsed.hostname):
        raise ValueError("Origin must contain only scheme and hostname")
    if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("HTTPS is required outside local development")
    # Accessing port validates invalid values and malformed authority syntax.
    port = parsed.port
    hostname = parsed.hostname.lower()
    if any(c.isspace() for c in hostname) or any(c in hostname for c in ("\\", "%")):
        raise ValueError("Invalid origin hostname")
    host = "[" + hostname + "]" if ":" in hostname else hostname.encode("idna").decode("ascii")
    standard_port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme + "://" + host + (":" + str(port) if port and port != standard_port else "")


def public_origin():
    return normalize_origin(os.environ.get("AUTO_PARTS_PUBLIC_ORIGIN", DEFAULT_ORIGIN))


def rp_id():
    return urlsplit(public_origin()).hostname


def valid_origin(value):
    # Browsers send a serialized origin, without paths or trailing slashes.
    try:
        return isinstance(value, str) and value == public_origin()
    except (ValueError, UnicodeError):
        return False
