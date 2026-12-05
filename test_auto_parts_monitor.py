"""Standalone monitor tests: real local TLS, pinned transport, no production calls.

Only the fixture's DNS/address mapping and CA are substituted. Certificate
verification, hostname verification, HTTP framing, deadlines and bodies are real.
Uses Python's standard library and the test host's openssl executable.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import http.client
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import auto_parts_monitor as monitor

HOST = "monitor-fixture.example.lt"
ORIGIN = "https://" + HOST
PUBLIC_ADDRESS = "93.184.216.34"


def dns_answer(address):
    return (socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM,
            socket.IPPROTO_TCP, "", (address, 443))


class MonitorValidationTests(unittest.TestCase):
    def test_only_clean_https_public_host_origins(self):
        self.assertEqual(monitor.approved_origin(ORIGIN + "/"), ORIGIN)
        for value in ("http://" + HOST, "https://localhost", "https://127.0.0.1", "https://[::1]",
                      "https://192.168.1.1", "https://user:PRIVATE_PASSWORD@" + HOST,
                      ORIGIN + ":443", ORIGIN + ":8443", ORIGIN + "/private", ORIGIN + "?secret=x",
                      ORIGIN + "#key", " " + ORIGIN, ORIGIN + "\n", "https://a.internal", "https://a.local",
                      "https://a.invalid", "https://%31%32%37.0.0.1", "https://a\\b.lt"):
            with self.subTest(value=value), self.assertRaises(monitor.MonitorError):
                monitor.approved_origin(value)

    def test_dns_rejects_mixed_private_and_special_answers(self):
        for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "192.168.1.1", "100.64.0.1",
                        "::1", "fc00::1", "fe80::1", "224.0.0.1", "ff02::1", "192.0.2.1"):
            with self.subTest(address=address), patch.object(monitor.socket, "getaddrinfo", return_value=[dns_answer(PUBLIC_ADDRESS), dns_answer(address)]):
                with self.assertRaisesRegex(monitor.MonitorError, "non_public_address"):
                    monitor.resolve_public(HOST)
        with patch.object(monitor.socket, "getaddrinfo", return_value=[dns_answer(PUBLIC_ADDRESS)]):
            self.assertEqual(monitor.resolve_public(HOST), PUBLIC_ADDRESS)

    def test_dns_timeout_and_transport_target_rejection(self):
        finish = threading.Event()
        with patch.object(monitor.socket, "getaddrinfo", side_effect=lambda *a, **k: finish.wait(.3)):
            start = time.monotonic()
            with self.assertRaisesRegex(monitor.MonitorError, "dns_timeout"):
                monitor.resolve_public(HOST, timeout=.03)
            self.assertLess(time.monotonic() - start, .2)
        finish.set()
        with patch.object(monitor, "PinnedHTTPS") as connection:
            for path, address, read_json in (("/api/backup", PUBLIC_ADDRESS, False),
                    ("/api/login", PUBLIC_ADDRESS, False), ("/health", "127.0.0.1", True),
                    ("/api/inquiries", PUBLIC_ADDRESS, True)):
                with self.assertRaises(monitor.MonitorError):
                    monitor.request(HOST, address, path, read_json=read_json)
            connection.assert_not_called()

    def test_connection_completed_after_deadline_never_starts_tls(self):
        connection = monitor.PinnedHTTPS(HOST, PUBLIC_ADDRESS, .1)
        connection.deadline = time.monotonic() - 1
        raw = Mock()
        with patch.object(monitor.socket, "create_connection", return_value=raw), \
                patch.object(connection._context, "wrap_socket") as wrap:
            with self.assertRaises(TimeoutError):
                connection.connect()
        raw.close.assert_called_once()
        wrap.assert_not_called()

    def test_machine_exit_and_errors_never_log_credentials_or_raw_exceptions(self):
        output = StringIO()
        with redirect_stderr(output):
            self.assertEqual(monitor.main(["--origin", "https://owner:PRIVATE_PASSWORD@" + HOST]), 2)
        self.assertNotIn("PRIVATE_PASSWORD", output.getvalue())
        output = StringIO()
        with patch.object(monitor, "run", side_effect=RuntimeError("PRIVATE_EXCEPTION")), redirect_stderr(output):
            self.assertEqual(monitor.main([]), 2)
        self.assertNotIn("PRIVATE_EXCEPTION", output.getvalue())
        for ok, expected in ((True, 0), (False, 1)):
            with patch.object(monitor, "run", return_value={"ok": ok}), redirect_stdout(StringIO()):
                self.assertEqual(monitor.main([]), expected)


@unittest.skipUnless(shutil.which("openssl"), "openssl required for real isolated TLS fixture")
class MonitorTlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="autovalta-monitor-tls-")
        cls.certificate = Path(cls.temp.name) / "fixture.crt"
        cls.key = Path(cls.temp.name) / "fixture.key"
        subprocess.run([shutil.which("openssl"), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=" + HOST, "-addext", "subjectAltName=DNS:" + HOST,
            "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", str(cls.key), "-out", str(cls.certificate)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.mode = "private"
        self.calls = []
        self.overrides = {}
        self.delay = 0
        fixture = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                fixture.calls.append((self.command, self.path, dict(self.headers)))
                if fixture.delay:
                    time.sleep(fixture.delay)
                if self.path == "/health":
                    default = (200, {"status": "ok"}, {})
                elif self.path == "/api/session":
                    default = (200, {"admin": False}, {})
                elif self.path == "/api/website/config":
                    default = (200, {"mode": "public", "phone": "PRIVATE_FIXTURE_CONTACT"}, {}) if fixture.mode == "public" else (401, {}, {})
                elif self.path == "/svetaine":
                    default = (200 if fixture.mode == "public" else 401, "<html>Fixture</html>", {})
                else:
                    default = (401, {"error": "Unauthorized"}, {})
                status, body, extra = fixture.overrides.get(self.path, default)
                raw = json.dumps(body).encode() if isinstance(body, (dict, list)) else body.encode() if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", extra.get("Content-Type", "application/json"))
                if "no_length" not in extra:
                    self.send_header("Content-Length", str(len(raw)))
                for key, value in extra.items():
                    if key not in ("no_length", "slow", "Content-Type"):
                        self.send_header(key, value)
                self.end_headers()
                try:
                    if extra.get("slow"):
                        for byte in raw:
                            self.wfile.write(bytes([byte])); self.wfile.flush(); time.sleep(.025)
                    else:
                        self.wfile.write(raw)
                except (OSError, ssl.SSLError):
                    pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, self.key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        original_context = ssl.create_default_context
        self.original_context = original_context
        self.stack.enter_context(patch.object(monitor.ssl, "create_default_context", side_effect=lambda: original_context(cafile=str(self.certificate))))
        actual_connect = socket.create_connection
        self.pinned = []
        def connect(address, timeout=None, *args, **kwargs):
            self.pinned.append(address)
            self.assertEqual(address, (PUBLIC_ADDRESS, 443))
            return actual_connect(("127.0.0.1", self.server.server_port), timeout, *args, **kwargs)
        self.stack.enter_context(patch.object(monitor.socket, "create_connection", side_effect=connect))
        actual_resolve = socket.getaddrinfo
        def resolve(host, port, *args, **kwargs):
            return [dns_answer(PUBLIC_ADDRESS)] if host == HOST else actual_resolve(host, port, *args, **kwargs)
        self.stack.enter_context(patch.object(monitor.socket, "getaddrinfo", side_effect=resolve))

    def test_actual_tls_private_and_public_monitor_with_anonymous_gets_only(self):
        for mode in ("private", "public"):
            self.mode = mode
            report = monitor.run(ORIGIN)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["site_mode"], mode)
            self.assertNotIn("PRIVATE_FIXTURE_CONTACT", json.dumps(report))
        self.assertTrue(self.pinned)
        for method, path, headers in self.calls:
            self.assertEqual(method, "GET")
            self.assertIn(path, monitor.ALLOWED_PATHS)
            self.assertNotIn("Cookie", headers)
            self.assertNotIn("Authorization", headers)
            self.assertEqual(headers["Host"], HOST)
        self.assertFalse(monitor.run(ORIGIN, expect_site="private")["ok"])

    def test_private_gate_failure_does_not_consume_or_log_response_body(self):
        self.overrides["/api/inquiries"] = (200, "PRIVATE_CUSTOMER_DATA" * 10000, {})
        with patch.object(http.client.HTTPResponse, "read", side_effect=AssertionError("No private body may be read")):
            self.assertEqual(monitor.request(HOST, PUBLIC_ADDRESS, "/api/inquiries"), (200, None))
        report = monitor.run(ORIGIN)
        self.assertFalse(report["ok"])
        self.assertNotIn("PRIVATE_CUSTOMER_DATA", json.dumps(report))
        self.assertFalse(next(value for value in report["checks"] if value["check"] == "private_inquiries")["ok"])

    def test_redirect_is_never_followed_or_logged(self):
        self.overrides["/health"] = (302, "PRIVATE_REDIRECT_BODY", {"Location": "https://user:PRIVATE_KEY@127.0.0.1/internal"})
        with self.assertRaisesRegex(monitor.MonitorError, "redirect_rejected"):
            monitor.request(HOST, PUBLIC_ADDRESS, "/health", read_json=True)
        self.assertEqual(len(self.calls), 1)
        report = monitor.run(ORIGIN)
        self.assertFalse(report["ok"])
        self.assertNotIn("PRIVATE_", json.dumps(report))
        self.assertEqual(sum(path == "/health" for _, path, _ in self.calls), 2)

    def test_oversized_encoded_invalid_and_slow_bodies_fail_with_bounded_codes(self):
        cases = ((b"x" * (monitor.MAX_BODY + 1), {}, "response_too_large"),
                 (b"x" * (monitor.MAX_BODY + 1), {"no_length": True}, "response_too_large"),
                 (b"not json", {}, "invalid_json"),
                 (b"{}", {"Content-Encoding": "gzip"}, "unexpected_encoding"),
                 (b"{}", {"Content-Type": "text/html"}, "invalid_content_type"))
        for body, headers, code in cases:
            self.overrides["/health"] = (200, body, headers)
            with self.subTest(code=code), self.assertRaisesRegex(monitor.MonitorError, code):
                monitor.request(HOST, PUBLIC_ADDRESS, "/health", read_json=True)
        self.overrides["/health"] = (200, {"status": "ok"}, {"slow": True})
        start = time.monotonic()
        with self.assertRaisesRegex(monitor.MonitorError, "request_timeout"):
            monitor.request(HOST, PUBLIC_ADDRESS, "/health", timeout=.1, read_json=True)
        self.assertLess(time.monotonic() - start, .6)

    def test_tls_hostname_and_certificate_verification_are_not_disabled(self):
        with self.assertRaisesRegex(monitor.MonitorError, "tls_failed"):
            monitor.request("other-fixture.example.lt", PUBLIC_ADDRESS, "/health", read_json=True)
        with patch.object(monitor.ssl, "create_default_context", side_effect=self.original_context):
            with self.assertRaisesRegex(monitor.MonitorError, "tls_failed"):
                monitor.request(HOST, PUBLIC_ADDRESS, "/health", read_json=True)

    def test_only_health_is_retried_and_total_deadline_is_enforced(self):
        self.overrides["/health"] = (503, {}, {})
        report = monitor.run(ORIGIN)
        self.assertFalse(report["ok"])
        self.assertEqual(sum(path == "/health" for _, path, _ in self.calls), 2)
        self.assertTrue(all(sum(path == wanted for _, path, _ in self.calls) == 1 for wanted in monitor.PRIVATE_PATHS))
        self.calls.clear()
        self.delay = .15
        start = time.monotonic()
        with patch.object(monitor, "RUN_BUDGET", .25), patch.object(monitor, "HEALTH_TIMEOUT", .1):
            report = monitor.run(ORIGIN, timeout=.1)
        self.assertFalse(report["ok"])
        self.assertLess(time.monotonic() - start, 1)


if __name__ == "__main__":
    unittest.main()
