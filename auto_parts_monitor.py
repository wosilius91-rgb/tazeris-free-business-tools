"""Anonymous, GET-only AUTOVALTA health/access checks, with no secrets required.

This program is an external monitor, not an application keep-alive mechanism.
It never logs response bodies, follows redirects, exports a backup, signs in,
submits an inquiry or changes inventory. It uses only Python's standard library.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import http.client
import ipaddress
import json
import os
import queue
import re
import socket
import ssl
import sys
from threading import Thread, Timer
import time
from urllib.parse import urlsplit

DEFAULT_ORIGIN = "https://tazeris-auto-parts.onrender.com"
PRIVATE_PATHS = ("/api/report", "/api/finance", "/api/settings", "/api/inquiries", "/api/valuation-requests")
ALLOWED_PATHS = frozenset(("/health", "/api/session", "/api/website/config", "/svetaine", *PRIVATE_PATHS))
MAX_BODY = 16384
RUN_BUDGET = 175
HEALTH_TIMEOUT = 60
JSON_PATHS = frozenset(("/health", "/api/session", "/api/website/config"))


class MonitorError(Exception):
    """Fixed error code only; raw network responses and errors are never logged."""


def approved_origin(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 300 or value != value.strip():
        raise MonitorError("invalid_origin")
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").encode("idna").decode("ascii").lower()
        if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.port is not None or parsed.path not in ("", "/")
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", hostname)
                or hostname.endswith((".localhost", ".local", ".internal", ".test", ".invalid", ".onion"))
                or any(ord(char) < 33 or ord(char) > 126 for char in value)):
            raise MonitorError("invalid_origin")
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            raise MonitorError("invalid_origin")
        return "https://" + hostname
    except (ValueError, UnicodeError):
        raise MonitorError("invalid_origin") from None


def resolve_public(host, timeout=5):
    if not 0 < timeout <= 10:
        raise MonitorError("invalid_timeout")
    results = queue.Queue(maxsize=1)
    def resolve():
        try:
            results.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except Exception:
            results.put(None)
    # DNS resolution itself has no portable socket timeout. A bounded daemon
    # lookup keeps one unavailable resolver from holding the monitor process.
    Thread(target=resolve, daemon=True).start()
    try:
        answers = results.get(timeout=timeout)
    except queue.Empty:
        raise MonitorError("dns_timeout") from None
    if not answers:
        raise MonitorError("dns_unavailable")
    try:
        addresses = {entry[4][0] for entry in answers}
        if not addresses or any(not ipaddress.ip_address(value).is_global
                                or ipaddress.ip_address(value).is_multicast for value in addresses):
            raise MonitorError("non_public_address")
    except (ValueError, TypeError, IndexError):
        raise MonitorError("dns_unavailable") from None
    # Prefer IPv4 where both families exist; use the validated literal directly.
    return sorted(addresses, key=lambda value: (":" in value, value))[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.address = address
        self.deadline = time.monotonic() + timeout
        self.transport = None

    def connect(self):
        raw = socket.create_connection((self.address, 443), max(.01, self.deadline - time.monotonic()))
        self.transport = raw
        try:
            if time.monotonic() >= self.deadline:
                raise TimeoutError()
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host, do_handshake_on_connect=False)
            self.transport = self.sock
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            self.sock.settimeout(remaining)
            self.sock.do_handshake()
        except BaseException:
            raw.close()
            raise


def request(host, address, path, *, timeout=10, read_json=False):
    approved_origin("https://" + host)
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        raise MonitorError("invalid_request") from None
    if (path not in ALLOWED_PATHS or not 0 < timeout <= 75
            or not ip.is_global or ip.is_multicast or read_json and path not in JSON_PATHS):
        raise MonitorError("invalid_request")
    client = PinnedHTTPS(host, address, timeout)
    expired = []
    def abort():
        expired.append(True)
        transport = client.transport
        if transport is not None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        client.close()
    timer = Timer(timeout, abort)
    timer.daemon = True
    timer.start()
    try:
        client.request("GET", path, headers={"User-Agent": "AUTOVALTA-Monitor/1.0",
                       "Accept": "application/json" if read_json else "*/*",
                       "Accept-Encoding": "identity", "Connection": "close"})
        response = client.getresponse()
        status = response.status
        if 300 <= status < 400:
            raise MonitorError("redirect_rejected")
        body = None
        if read_json and status == 200:
            if response.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise MonitorError("invalid_content_type")
            if response.getheader("Content-Encoding", "identity").strip().lower() != "identity":
                raise MonitorError("unexpected_encoding")
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdecimal() or int(length) > MAX_BODY):
                raise MonitorError("response_too_large")
            raw = response.read(MAX_BODY + 1)
            if expired:
                raise MonitorError("request_timeout")
            if len(raw) > MAX_BODY:
                raise MonitorError("response_too_large")
            try:
                body = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                raise MonitorError("invalid_json") from None
        if expired:
            raise MonitorError("request_timeout")
        return status, body
    except MonitorError:
        raise
    except (TimeoutError, socket.timeout):
        raise MonitorError("request_timeout") from None
    except ssl.SSLError:
        raise MonitorError("tls_failed") from None
    except Exception:
        raise MonitorError("request_timeout" if expired else "connection_failed") from None
    finally:
        timer.cancel()
        client.close()


def _check(name, host, address, path, predicate, *, timeout, read_json=False, deadline=None):
    start = time.monotonic()
    result = {"check": name, "ok": False}
    try:
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                raise MonitorError("monitor_timeout")
        status, body = request(host, address, path, timeout=timeout, read_json=read_json)
        result.update(status=status, ok=bool(predicate(status, body)))
        if not result["ok"]:
            result["error"] = "unexpected_response"
    except MonitorError as exc:
        result["error"] = str(exc)
    result["duration_ms"] = round((time.monotonic() - start) * 1000)
    return result


def run(origin=DEFAULT_ORIGIN, *, expect_site="auto", timeout=10, dns_timeout=5):
    origin = approved_origin(origin)
    if expect_site not in ("auto", "private", "public") or not 0 < timeout <= 75:
        raise MonitorError("invalid_configuration")
    host = urlsplit(origin).hostname
    started = time.monotonic()
    deadline = started + RUN_BUDGET
    report = {"origin": origin, "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "ok": False, "site_mode": "unknown", "checks": []}
    try:
        address = resolve_public(host, dns_timeout)
    except MonitorError as exc:
        report["checks"].append({"check": "public_dns", "ok": False, "error": str(exc)})
        report["duration_ms"] = round((time.monotonic() - started) * 1000)
        return report
    report["checks"].append({"check": "public_dns", "ok": True})
    # Allow a sleeping free service to start. Only health is retried once, and
    # every later check shares the same total deadline. No keep-alive loop.
    for attempt in (1, 2):
        health = _check("database_health", host, address, "/health",
                        lambda status, body: status == 200 and body == {"status": "ok"},
                        timeout=HEALTH_TIMEOUT, read_json=True, deadline=deadline)
        health["attempts"] = attempt
        if health["ok"] or health.get("error") in ("redirect_rejected", "tls_failed", "invalid_content_type", "response_too_large"):
            break
    report["checks"].append(health)
    jobs = [("anonymous_session", "/api/session", lambda status, body: status == 200 and body == {"admin": False}, True)]
    jobs.extend(("private_" + path.rsplit("/", 1)[1].replace("-", "_"), path,
                 lambda status, body: status == 401, False) for path in PRIVATE_PATHS)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(_check, name, host, address, path, predicate, timeout=timeout, read_json=read_json, deadline=deadline)
                   for name, path, predicate, read_json in jobs]
        report["checks"].extend(future.result() for future in futures)
    # The website may deliberately move from private preparation to public use.
    # Discover its explicit anonymous mode, then validate the matching page gate.
    try:
        remaining = min(timeout, deadline - time.monotonic())
        if remaining <= 0:
            raise MonitorError("monitor_timeout")
        status, config = request(host, address, "/api/website/config", timeout=remaining, read_json=True)
        if status == 401:
            mode = "private"
        elif status == 200 and isinstance(config, dict) and config.get("mode") == "public":
            mode = "public"
        else:
            raise MonitorError("invalid_site_mode")
        report["site_mode"] = mode
        mode_ok = expect_site == "auto" or expect_site == mode
        report["checks"].append({"check": "website_mode", "ok": mode_ok,
                                 **({} if mode_ok else {"error": "unexpected_site_mode"})})
        report["checks"].append(_check("website_page", host, address, "/svetaine",
            lambda status, body: status == (200 if mode == "public" else 401), timeout=timeout, deadline=deadline))
    except MonitorError as exc:
        report["checks"].append({"check": "website_mode", "ok": False, "error": str(exc)})
    report["duration_ms"] = round((time.monotonic() - started) * 1000)
    report["ok"] = all(check["ok"] for check in report["checks"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="AUTOVALTA anoniminė veikimo ir prieigos patikra")
    parser.add_argument("--origin", default=os.environ.get("AUTO_PARTS_PUBLIC_ORIGIN", DEFAULT_ORIGIN))
    parser.add_argument("--expect-site", choices=("auto", "private", "public"),
                        default=os.environ.get("AUTO_PARTS_MONITOR_EXPECT_SITE", "auto"))
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args(argv)
    try:
        report = run(args.origin, expect_site=args.expect_site, timeout=args.timeout)
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["ok"] else 1
    except Exception as exc:
        error = str(exc) if isinstance(exc, MonitorError) else "monitor_configuration_failed"
        print(json.dumps({"ok": False, "error": error}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
