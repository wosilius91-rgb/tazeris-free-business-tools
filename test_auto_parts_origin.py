"""The hosting origin is explicit; unknown hosts never gain write access."""
import os
import unittest
from unittest.mock import patch
import auto_parts_origin as origin


class OriginTests(unittest.TestCase):
    def test_existing_installation_keeps_original_origin(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(origin.public_origin(), origin.DEFAULT_ORIGIN)
            self.assertTrue(origin.valid_origin(origin.DEFAULT_ORIGIN))
            self.assertEqual(origin.rp_id(), "tazeris-auto-parts.onrender.com")

    def test_new_host_does_not_trust_previous_or_foreign_hosts(self):
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": "https://example.test/"}):
            self.assertEqual(origin.public_origin(), "https://example.test")
            self.assertTrue(origin.valid_origin("https://example.test"))
            for value in (origin.DEFAULT_ORIGIN, "https://example.test.evil.test", "null", "", "https://example.test/"):
                self.assertFalse(origin.valid_origin(value))

    def test_invalid_configuration_fails_closed(self):
        for value in ("http://example.test", "https://user:pass@example.test", "https://example.test/path", "https://example.test?x=1", "https://example.test#x", "https://example.test:wrong", " https://example.test"):
            with self.subTest(value=value), patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": value}):
                with self.assertRaises(ValueError):
                    origin.public_origin()
                self.assertFalse(origin.valid_origin("https://example.test"))

    def test_local_development_origin_is_explicit(self):
        with patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": "http://127.0.0.1:8123"}):
            self.assertEqual(origin.public_origin(), "http://127.0.0.1:8123")
            self.assertTrue(origin.valid_origin("http://127.0.0.1:8123"))
            self.assertFalse(origin.valid_origin("http://127.0.0.1:8124"))
