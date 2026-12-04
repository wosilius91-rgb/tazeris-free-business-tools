"""Offline integration check for the installed search/HTTP dependency pair."""

import unittest
from unittest.mock import patch


class SearchTransportDependenciesTests(unittest.TestCase):
    def test_real_http_client_constructs_without_an_http_request(self):
        # Mocked search results do not construct the native transport and missed
        # ddgs 9.5.5 + primp 2.0.2 raising BuilderError before the first request.
        from ddgs.http_client import HttpClient

        with patch.object(HttpClient, "request", side_effect=AssertionError("Offline test must not send HTTP")) as request:
            client = HttpClient(timeout=1)
            self.assertIsNotNone(client.client)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
