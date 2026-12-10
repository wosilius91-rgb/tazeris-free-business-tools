"""Offline Meta Page permission tests. No real credentials or network calls."""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

import auto_parts_meta as meta
import auto_parts_publication as publication


class MetaPageTests(unittest.TestCase):
    def setUp(self):
        self.creds = ("123456789", "synthetic_app_token_123456", "synthetic_page_token_123456")
        self.debug = {"is_valid": True, "app_id": self.creds[0], "type": "PAGE",
                      "profile_id": meta.PAGE_ID, "expires_at": int(time.time()) + 600,
                      "scopes": sorted(meta.REQUIRED_SCOPES),
                      "granular_scopes": [{"scope": "pages_manage_posts", "target_ids": [meta.PAGE_ID]}]}

    def test_missing_configuration_never_calls_meta(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(meta, "_graph") as graph:
            result = meta.test_connection()
            self.assertEqual(result["state"], "not_connected")
            self.assertFalse(result["publishing_enabled"])
            graph.assert_not_called()

    def test_exact_page_and_scopes_only_verify_read_access(self):
        with patch.object(meta, "_credentials", return_value=self.creds), patch.object(meta, "_graph", side_effect=[{"data": self.debug}, {"id": meta.PAGE_ID}]) as graph:
            result = meta.test_connection()
            self.assertEqual(result["state"], "permissions_verified")
            self.assertFalse(result["publishing_enabled"])
            self.assertNotIn(self.creds[2], str(result))
            self.assertEqual([x.args[0] for x in graph.call_args_list], ["debug_token", "me"])
            self.assertFalse(publication.ENABLED_CONNECTORS)

    def test_rejects_wrong_app_type_expired_and_missing_scope(self):
        for change in ({"type": "USER"}, {"app_id": "999999"}, {"is_valid": False},
                       {"expires_at": 1}, {"scopes": ["pages_read_engagement"]},
                       {"profile_id": "123456"}, {"granular_scopes": [{"scope": "pages_manage_posts", "target_ids": ["123456"]}]}):
            with self.subTest(change=change), patch.object(meta, "_credentials", return_value=self.creds), patch.object(meta, "_graph", return_value={"data": dict(self.debug, **change)}) as graph:
                self.assertEqual(meta.test_connection()["state"], "permissions_unverified")
                graph.assert_called_once()

    def test_wrong_page_and_graph_error_do_not_enable(self):
        for response, expected in (({"id": "123456"}, "wrong_page"), (ValueError("private secret"), "unavailable")):
            with patch.object(meta, "_credentials", return_value=self.creds), patch.object(meta, "_graph", side_effect=[{"data": self.debug}, response]):
                result = meta.test_connection()
                self.assertEqual(result["state"], expected)
                self.assertFalse(result["publishing_enabled"])
                self.assertNotIn("private secret", str(result))

    def test_admin_and_origin_required_and_no_publish_action(self):
        h = SimpleNamespace(path="/api/meta/page", command="POST", headers={"Origin": "https://example.invalid"})
        with patch("auto_parts_api.reply") as reply, patch("auto_parts_api.admin", return_value=False), patch("auto_parts_origin.valid_origin", return_value=False), patch.object(meta, "test_connection") as probe:
            self.assertTrue(meta.handle(h))
            self.assertEqual(reply.call_args.args[1], 403)
            h.command = "GET"
            self.assertTrue(meta.handle(h))
            self.assertEqual(reply.call_args.args[1], 401)
            probe.assert_not_called()
        h.command = "POST"
        with patch("auto_parts_api.reply") as reply, patch("auto_parts_api.admin", return_value=True), patch("auto_parts_origin.valid_origin", return_value=True), patch("auto_parts_api.body", return_value={"action": "publish"}), patch.object(meta, "test_connection") as probe:
            self.assertTrue(meta.handle(h))
            self.assertEqual(reply.call_args.args[1], 400)
            probe.assert_not_called()
