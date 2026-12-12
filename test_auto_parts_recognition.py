"""Private provider boundary and real PostgreSQL integration; no real API keys.

Only external model/search/page requests are replaced with synthetic fixtures.
Authentication, encryption, quotas, queue transitions and the HTTP handler run
against disposable local storage.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import http.client
import http.server
from io import BytesIO
import json
import os
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from urllib.parse import urlparse
import uuid

from PIL import Image

import auto_parts_recognition as recognition
import auto_parts_storage as store
import auto_parts_valuation_queue as queue

ACCOUNT = "0123456789abcdef0123456789abcdef"
TOKEN = "synthetic_test_token_not_a_real_credential_123"
CONFIG = {"account_id": ACCOUNT, "token": TOKEN}
CONNECT = {"account_id": ACCOUNT, "api_token": TOKEN, "free_plan_confirmed": True}
ORIGIN = "https://tazeris-auto-parts.onrender.com"
IDENTITY = {
    "name": "CB radijo stotelė President Teddy II",
    "description": "Testinė naudota radijo ryšio stotelė. Veikimas nepatikrintas.",
    "search_query": "President Teddy II CB radijo stotelė",
    "visible_codes": [], "confidence": "high", "condition": "used_unknown",
    "kind": "part", "uncertainties": ["Veikimas nepatikrintas."],
}


class Reply(BytesIO):
    def __init__(self, value, url):
        super().__init__(value if isinstance(value, bytes) else json.dumps(value).encode())
        self.url = url

    def geturl(self):
        return self.url


@contextmanager
def provider(value=None, *, error=None, raw=None):
    """Replace only urllib's outgoing HTTP operation, keeping real request setup."""
    calls = []

    def open_request(opener, request, timeout):
        calls.append((opener, request, timeout))
        if error is not None:
            raise error
        payload = raw if raw is not None else {"success": True, "result": {"response": json.dumps(value)}}
        return Reply(payload, request.full_url)

    with patch.object(urllib.request.OpenerDirector, "open", new=open_request):
        yield calls


class RecognitionPreviewQualityTests(unittest.TestCase):
    def test_preview_keeps_high_quality_when_byte_budget_allows(self):
        # Synthetic small-print fixture; no owner's photos or metadata in Git.
        from PIL import ImageDraw
        source = Image.new("RGB", (1536, 710), (38, 38, 38))
        draw = ImageDraw.Draw(source)
        for y in range(40, 670, 45):
            draw.text((120, y), "MODEL TEST 1234567890", fill=(240, 240, 240))
        raw = BytesIO()
        source.save(raw, "PNG")
        encoded = base64.b64decode(queue.preview(raw.getvalue()))
        self.assertLessEqual(len(encoded), 45000)
        with Image.open(BytesIO(encoded)) as actual:
            self.assertEqual(actual.size, (768, 355))
            reference = BytesIO()
            Image.new("RGB", (16, 16)).save(reference, "JPEG", quality=90)
            with Image.open(reference) as expected:
                self.assertEqual(actual.quantization, expected.quantization)
            self.assertFalse(actual.getexif())
        # Provider sanitization applies the same bounded encoder a second time.
        sanitized = base64.b64decode(queue.preview(encoded))
        self.assertLessEqual(len(sanitized), 45000)
        with Image.open(BytesIO(sanitized)) as actual:
            self.assertEqual(actual.size, (768, 355))
            self.assertFalse(actual.getexif())

    def test_complex_preview_remains_bounded(self):
        import random
        rng = random.Random(20261210)
        source = Image.frombytes("RGB", (768, 768), rng.randbytes(768 * 768 * 3))
        raw = BytesIO()
        source.save(raw, "PNG")
        encoded = base64.b64decode(queue.preview(raw.getvalue()))
        self.assertLessEqual(len(encoded), 45000)
        with Image.open(BytesIO(encoded)) as actual:
            self.assertEqual(actual.format, "JPEG")
            self.assertLessEqual(max(actual.size), 768)
            self.assertFalse(actual.getexif())


class RecognitionDraftEvidenceTests(unittest.TestCase):
    @staticmethod
    def offer(url, price=100, condition="used"):
        return dict(url=url, title=IDENTITY["name"], price=price, currency="EUR",
                    condition=condition, source="product_page", evidence="jsonld_offer",
                    verified=True, active=True, identity_match="exact",
                    observed_at=datetime.now(timezone.utc).isoformat())

    def draft(self, sources, market, condition="used_unknown"):
        return queue.recognition_draft(dict(name=IDENTITY["name"],
            description=IDENTITY["description"], sources=sources,
            condition=condition, confidence=0.9, market=market, pricing_state="ready"))

    def test_listing_aliases_do_not_inflate_comparable_count(self):
        first=self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        alias=self.offer("https://skelbiu.lt/skelbimai/kita-antraste-12345678.html?utm_source=fixture")
        draft=self.draft([first, alias], 100)
        self.assertEqual(draft["comparable_count"], 1)
        self.assertEqual(len(draft["sources"]), 1)
        self.assertTrue(draft["preliminary"])
        self.assertEqual(draft["market"], 100)
        self.assertEqual(draft["quick"], 80)

    def test_stale_or_future_offer_cannot_price_new_recognition_draft(self):
        fresh=self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        other=self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html")
        for age in (timedelta(minutes=16), timedelta(minutes=-2)):
            with self.subTest(age=age):
                stale=dict(other, observed_at=(datetime.now(timezone.utc)-age).isoformat())
                for sources in ([stale], [fresh, stale], [stale, fresh]):
                    draft=self.draft(sources, 100)
                    self.assertIsNone(draft["market"])
                    self.assertIsNone(draft["quick"])
                    self.assertEqual(draft["pricing_state"], "needs_price")
                    rejected=next(s for s in draft["sources"] if s["url"]==stale["url"])
                    self.assertNotIn("price", rejected)
                    self.assertIn("patikrinimo laikas", draft["notice"])
        self.assertEqual(self.draft([fresh, other], 100)["market"], 100)

    def test_duplicate_cannot_bias_median(self):
        first=self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        other=self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html", 150)
        draft=self.draft([first, first, other], 100)
        self.assertEqual(draft["comparable_count"], 2)
        self.assertIsNone(draft["market"])
        self.assertIsNone(draft["quick"])
        self.assertEqual(draft["pricing_state"], "needs_price")
        self.assertEqual(self.draft([first, first, other], 125)["market"], 125)

    def test_rejected_quote_replaces_success_notice(self):
        first=self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        second=self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html", 150)
        for state, sources, amount, message in (
                ("ready", [first, second], 100, "medianos"),
                ("evaluating", [first], 100, "nebaigtas"),
                ("ready", [{"url":first["url"], "title":"Search excerpt"}], 100, "įrodymų")):
            with self.subTest(state=state, sources=sources):
                draft=queue.recognition_draft(dict(name=IDENTITY["name"],
                    description=IDENTITY["description"], condition="used", confidence=0.9,
                    sources=sources, market=amount, pricing_state=state,
                    notice="Kaina patvirtinta."))
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertIn("Kaina nepatvirtinta", draft["notice"])
                self.assertIn(message, draft["notice"])

    def test_conflicting_prices_and_mixed_conditions_require_review(self):
        url="https://www.skelbiu.lt/skelbimai/radija-12345678.html"
        first=self.offer(url)
        different=self.offer(url, 150)
        new=self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html", 100, "new")
        for sources in ([first, different], [first, new],
                        [first, self.offer(url, 100, "new")]):
            with self.subTest(sources=sources):
                draft=self.draft(sources, 100)
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertIn("nepatvirtinta", draft["notice"])

    def test_contradictory_original_page_alias_is_not_verified(self):
        url = "https://www.skelbiu.lt/skelbimai/radija-12345678.html"
        first = self.offer(url)
        alias = "https://skelbiu.lt/skelbimai/kita-antraste-12345678.html?utm_source=fixture"
        for conflicting in (
            dict(self.offer(alias), title="Visai kitas modelis"),
            dict(self.offer(alias), active=False),
            dict(self.offer(alias), identity_match="different"),
            dict(self.offer(alias), condition="new"),
            self.offer(alias, 150),
        ):
            for sources in ([first, conflicting], [conflicting, first]):
                with self.subTest(sources=sources):
                    draft = self.draft(sources, 100)
                    self.assertIsNone(draft["market"])
                    self.assertIsNone(draft["quick"])
                    self.assertEqual(draft["comparable_count"], 0)
                    self.assertEqual(len(draft["sources"]), 1)
                    self.assertNotIn("price", draft["sources"][0])
                    self.assertNotIn("verified", draft["sources"][0])
                    self.assertIn("prieštarauja", draft["notice"])

    def test_recognition_draft_rechecks_condition_against_target(self):
        new = self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html", 100, "new")
        used = self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html", 100, "used")
        for sources, condition in (([new], "used_unknown"), ([used], "new"), ([used], "unknown")):
            with self.subTest(condition=condition, sources=sources):
                draft = self.draft(sources, 100, condition)
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertIn("nepatvirtinta", draft["notice"])
        self.assertEqual(self.draft([new], 100, "new")["market"], 100)
        self.assertEqual(self.draft([used], 100, "used_unknown")["market"], 100)

    def test_ambiguous_car_retains_description_but_not_proposed_prices(self):
        sources = [self.offer("https://www.skelbiu.lt/skelbimai/transport-12345678.html", 2100),
                   self.offer("https://www.skelbiu.lt/skelbimai/transport-87654321.html", 2300)]
        for source in sources:
            source["title"] = "Volkswagen Transporter 2007"
        for query, condition, message in (
                ("Volkswagen Transporter 2003–2009", "used", "metai nepatvirtinti"),
                ("Volkswagen Transporter 2007", "used_unknown", "būklė nepatvirtinta")):
            with self.subTest(query=query, condition=condition):
                desc = "Matomas Volkswagen Transporter T5."
                draft = queue.recognition_draft(dict(name="Volkswagen Transporter T5",
                    description=desc, search_query=query, sources=sources,
                    condition=condition, kind="car", confidence=0.9, market=2200, pricing_state="ready"))
                self.assertEqual((draft["description"], draft["market"], draft["quick"]), (desc, None, None))
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertIn(message, draft["notice"])

    def test_recognition_draft_rechecks_price_dispersion(self):
        first = self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html", 100)
        second = self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html", 300)
        draft = self.draft([first, second], 200)
        self.assertIsNone(draft["market"])
        self.assertIsNone(draft["quick"])
        self.assertIn("labai skiriasi", draft["notice"])
        second["price"] = 250
        self.assertEqual(self.draft([first, second], 175)["market"], 175)

    def test_low_confidence_cannot_persist_a_stale_automatic_quote(self):
        first=self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        second=self.offer("https://www.skelbiu.lt/skelbimai/radija-87654321.html", 150)
        for confidence in (0.2, 0.49, True, None, "high", float("nan")):
            with self.subTest(confidence=confidence):
                draft=queue.recognition_draft(dict(name=IDENTITY["name"],
                    description=IDENTITY["description"], condition="used", confidence=confidence,
                    sources=[first, second], market=125, pricing_state="ready", notice="Kaina patvirtinta."))
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertEqual(draft["comparable_count"], 2)
                self.assertEqual(draft["name"], IDENTITY["name"])
                self.assertIn("nepakankamai patikimas", draft["notice"])
        for confidence in (0.6, 0.9):
            draft=queue.recognition_draft(dict(name=IDENTITY["name"], description=IDENTITY["description"],
                condition="used", confidence=confidence, sources=[first, second], market=125, pricing_state="ready"))
            self.assertEqual(draft["market"], 125)
            self.assertEqual(draft["quick"], 100)

    def test_missing_identity_metadata_cannot_confirm_automatic_prices(self):
        offer = self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        complete = dict(name=IDENTITY["name"], description=IDENTITY["description"],
                        condition="used", confidence=0.9, sources=[offer],
                        market=100, pricing_state="ready", notice="Kaina patvirtinta.")
        for field in ("condition", "confidence"):
            with self.subTest(field=field):
                incomplete = dict(complete)
                del incomplete[field]
                draft = queue.recognition_draft(incomplete)
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertEqual(draft["pricing_state"], "needs_price")
                self.assertEqual(draft["name"], complete["name"])
                self.assertEqual(draft["comparable_count"], 1)
                self.assertIn("nepatvirtinta", draft["notice"])
        self.assertEqual(queue.recognition_draft(complete)["market"], 100)

    def test_unverified_search_leads_survive_private_draft_without_a_price(self):
        url="https://www.skelbiu.lt/skelbimai/radija-12345678.html"
        draft=queue.recognition_draft(dict(name=IDENTITY["name"],description=IDENTITY["description"],
            sources=[dict(url=url,title="Paieškos rezultatas",price=20,verified=False)],
            market=None,pricing_state="needs_price"))
        self.assertEqual(draft["sources"],[dict(url=url,title="Paieškos rezultatas")])
        self.assertEqual(draft["comparable_count"],0)
        self.assertIsNone(draft["market"])
        self.assertIsNone(draft["quick"])

    def test_foreign_urls_are_not_saved_as_local_market_leads(self):
        local = self.offer("https://www.skelbiu.lt/skelbimai/radija-12345678.html")
        foreign = self.offer("https://example.com/radio-87654321", 150)
        for sources in ([foreign], [dict(foreign, verified=False)],
                        [local, foreign], [foreign, local]):
            with self.subTest(sources=sources):
                draft = self.draft(sources, 125)
                self.assertIsNone(draft["market"])
                self.assertIsNone(draft["quick"])
                self.assertTrue(all(source["url"].endswith("12345678.html")
                                    for source in draft["sources"]))
        self.assertEqual(self.draft([local], 100)["market"], 100)

    def test_verified_original_replaces_search_excerpt(self):
        url="https://www.skelbiu.lt/skelbimai/radija-12345678.html"
        draft=self.draft([dict(url=url, title="Search excerpt"), self.offer(url)], 100)
        self.assertEqual(draft["comparable_count"], 1)
        self.assertEqual(len(draft["sources"]), 1)
        self.assertTrue(draft["sources"][0]["verified"])
        self.assertEqual(draft["market"], 100)


class ProviderBoundaryTests(unittest.TestCase):
    def test_unstructured_car_hint_cannot_claim_mechanical_condition(self):
        image = BytesIO()
        Image.new("RGB", (20, 20), "red").save(image, "JPEG")
        car = dict(IDENTITY, name="Volkswagen Transporter T5",
                   description="Matomas Volkswagen Transporter T5.",
                   search_query="Volkswagen Transporter 2007", kind="car", condition="used")
        for hint in ("", "Volkswagen Transporter 2007"):
            with self.subTest(hint=hint):
                claim = {"previews": [base64.b64encode(image.getvalue()).decode()], "hint": hint}
                with patch.object(recognition, "credentials", return_value=CONFIG), \
                        patch.object(recognition, "_reserve_attempt"), \
                        patch("auto_parts_market._lookup") as lookup, provider(car) as calls:
                    result = recognition.recognise(claim)
                self.assertEqual(len(calls), 1)
                lookup.assert_not_called()
                self.assertEqual(result["description"], car["description"])
                self.assertEqual(result["condition"], "used_unknown")
                self.assertEqual((result["market"], result["quick"]), (None, None))
                self.assertIn("būklė nepatvirtinta", result["notice"])

    def test_supported_response_envelopes_and_fixed_request(self):
        outputs = [
            {"success": True, "result": {"response": {"ok": True}}},
            {"success": True, "result": {"response": '```json\n{"ok":true}\n```'}},
            {"result": {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]}},
            {"choices": [{"message": {"parsed": {"ok": True}}}]},
        ]
        for output in outputs:
            with self.subTest(output=output), provider(raw=output) as calls:
                self.assertEqual(recognition._request_model(CONFIG, [{"role": "user", "content": "fixture"}]), {"ok": True})
                opener, request, timeout = calls[0]
                self.assertEqual(request.full_url, recognition.API_ROOT + ACCOUNT + "/ai/run/" + recognition.MODEL)
                self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
                self.assertEqual(timeout, recognition.REQUEST_TIMEOUT)
                self.assertTrue(any(isinstance(handler, recognition._NoRedirect) for handler in opener.handlers))
                data = json.loads(request.data)
                self.assertEqual(data["n"], 1)
                self.assertFalse(data["stream"])
                self.assertFalse(data["store"])
                self.assertFalse(data["chat_template_kwargs"]["enable_thinking"])
                self.assertEqual(data["response_format"], {"type": "json_object"})

    def test_malformed_provider_data_is_safe_and_not_retried_forever(self):
        values = [None, [], "secret " + TOKEN, {"result": None}, {"result": []},
                  {"result": {"choices": None}}, {"result": {"choices": [None]}},
                  {"result": {"choices": [{"message": None}]}},
                  {"result": {"choices": [{"finish_reason": "length", "message": {"content": '{"ok":true}'}}]}},
                  {"result": {"response": []}}, {"result": {"response": "[1,2]"}},
                  {"result": {"response": "not JSON " + TOKEN}},
                  {"success": False, "errors": [{"message": TOKEN}]},
                  b"x" * (recognition.MAX_REPLY + 1), b"[" * 2000]
        for value in values:
            raw = json.dumps(value).encode() if not isinstance(value, bytes) else value
            with self.subTest(kind=type(value).__name__), provider(raw=raw):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertFalse(caught.exception.retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message + str(caught.exception))

    def test_ambiguous_or_incomplete_model_response_fails_closed(self):
        cases = [
            b'{"success":false,"success":true,"result":{"response":{"ok":true}}}',
            b'{"result":{"response":{"confidence":"low","confidence":"high"}}}',
            b'{"result":{"response":{"name":"first","name":"second"}}}',
            {"result": {"response": '{"confidence":"low","confidence":"high"}'}},
            {"result": {"response": '{"name":"first","name":"second"}'}},
            {"result": {"response": '{"value":NaN}'}},
            b'{"result":{"response":{"value":Infinity}}}',
            {"result": {"finish_reason": "length", "response": {"ok": True}}},
            {"result": {"choices": [{"finish_reason": "stop",
                                     "message": {"content": '{"name":"first","name":"second"}'}}]}},
        ]
        for payload in cases:
            with self.subTest(payload=payload), provider(raw=payload):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertFalse(caught.exception.retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message + str(caught.exception))

    def test_conflicting_model_envelopes_never_select_a_first_answer(self):
        choice = {"finish_reason": "stop", "message": {"content": '{"ok":true}'}}
        cases = [
            {"success": "true", "result": {"response": {"ok": True}}},
            {"success": True, "errors": [{"message": TOKEN}], "result": {"response": {"ok": True}}},
            {"result": {"error": TOKEN, "response": {"ok": True}}},
            {"success": True, "error": TOKEN, "result": {"response": {"ok": True}}},
            {"result": {"errors": [{"message": TOKEN}], "response": {"ok": True}}},
            {"result": {"success": False, "response": {"ok": True}}},
            {"result": {"success": "true", "response": {"ok": True}}},
            {"result": {"response": {"ok": True}, "choices": [choice]}},
            {"result": {"choices": [choice, choice]}},
            {"result": {"choices": [{"message": {"content": '{"ok":true}', "parsed": {"ok": False}}}]}},
            {"result": {"choices": [{"message": {"content": '{"ok":true}', "refusal": TOKEN}}]}},
            {"result": {"choices": [{"message": {"content": '{"ok":true}', "tool_calls": [{"id": TOKEN}]}}]}},
            {"result": {"choices": [{"message": {"content": '{"ok":true}', "function_call": {"name": TOKEN}}}]}},
        ]
        for payload in cases:
            with self.subTest(payload=payload), provider(raw=payload):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertFalse(caught.exception.retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message + str(caught.exception))

    def test_transport_quota_auth_and_timeout_errors_are_redacted(self):
        for code, retryable in ((301, False), (307, False), (400, False), (401, False), (403, False),
                                (402, False), (408, True), (429, False), (500, True), (503, True)):
            error = urllib.error.HTTPError("https://example.invalid/" + TOKEN, code, TOKEN, {}, None)
            with self.subTest(code=code), provider(error=error):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message + str(caught.exception))
        for error in (TimeoutError(TOKEN), urllib.error.URLError(TOKEN), OSError(TOKEN)):
            with self.subTest(kind=type(error).__name__), provider(error=error):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertTrue(caught.exception.retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message + str(caught.exception))

    def test_capacity_is_retried_but_daily_quota_is_not(self):
        for code, retryable in ((3040, True), (3036, False), (12345, False)):
            body = {"errors": [{"code": code, "message": TOKEN}]}
            error = urllib.error.HTTPError("https://example.invalid", 429, TOKEN, {},
                                           BytesIO(json.dumps(body).encode()))
            with self.subTest(code=code), provider(error=error):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message)
            with provider(raw={"success": False, **body}):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertEqual(caught.exception.retryable, retryable)

    def test_provider_error_body_respects_remaining_deadline_and_size(self):
        class NeverRead(BytesIO):
            def read(self, *args):
                raise AssertionError("Expired provider body must not be read")
            read1 = read

        # Opening the request has already consumed the entire time budget.
        # The HTTP status still gives a safe fallback, without reading its body.
        error = urllib.error.HTTPError("https://example.invalid", 429, TOKEN, {}, NeverRead())
        with provider(error=error), patch.object(recognition.time, "monotonic", side_effect=[0, 56]):
            with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                recognition._request_model(CONFIG, [])
        self.assertFalse(caught.exception.retryable)
        self.assertIn("kvota", caught.exception.user_message)
        self.assertNotIn(TOKEN, caught.exception.user_message)

        # A long error envelope cannot bypass the smaller error-body budget.
        error = urllib.error.HTTPError("https://example.invalid", 403, TOKEN, {}, BytesIO(b"x" * 16385))
        with provider(error=error):
            with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                recognition._request_model(CONFIG, [])
        self.assertIn("prisijungimas atmestas", caught.exception.user_message)
        self.assertNotIn(TOKEN, caught.exception.user_message)

    def test_provider_rejects_body_or_eof_returned_after_deadline(self):
        raw = json.dumps({"result": {"response": {"ok": True}}}).encode()
        # One read returns the data and the next confirms EOF. Both must
        # complete before the same absolute deadline.
        for clock in ([0, 1, 56], [0, 1, 2, 3, 56]):
            with self.subTest(clock=clock), provider(raw=raw):
                with patch.object(recognition.time, "monotonic", side_effect=clock):
                    with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                        recognition._request_model(CONFIG, [])
                self.assertTrue(caught.exception.retryable)

    def test_truncated_provider_body_cannot_be_accepted_as_valid_json(self):
        raw = json.dumps({"result": {"response": {"ok": True}}}).encode()
        response = Reply(raw, recognition.API_ROOT + ACCOUNT + "/ai/run/" + recognition.MODEL)
        response.headers = {"Content-Length": str(len(raw) + 10)}
        with patch.object(urllib.request.OpenerDirector, "open", return_value=response):
            with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                recognition._request_model(CONFIG, [])
        self.assertTrue(caught.exception.retryable)

        # A truncated error body may contain valid-looking provider codes.
        # The HTTP status alone must determine the safe fallback.
        raw = json.dumps({"errors": [{"code": 3040, "message": TOKEN}]}).encode()
        error = urllib.error.HTTPError("https://example.invalid", 429, TOKEN,
            {"Content-Length": str(len(raw) + 10)}, BytesIO(raw))
        with provider(error=error):
            with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                recognition._request_model(CONFIG, [])
        self.assertFalse(caught.exception.retryable)
        self.assertIn("kvota", caught.exception.user_message)
        self.assertNotIn(TOKEN, caught.exception.user_message)

    def test_ambiguous_provider_http_framing_is_rejected(self):
        from email.message import Message
        raw = json.dumps({"result": {"response": {"ok": True}}}).encode()
        length = str(len(raw))
        cases = [
            [("Content-Length", length), ("Content-Length", str(len(raw) + 10))],
            [("Content-Length", length), ("Content-Length", length)],
            [("Content-Length", length), ("Transfer-Encoding", "chunked")],
            [("Transfer-Encoding", "chunked"), ("Transfer-Encoding", "chunked")],
            [("Transfer-Encoding", "gzip, chunked")],
            [("Content-Length", length + ", " + length)],
            [("Content-Encoding", "gzip")],
            [("Content-Encoding", "identity"), ("Content-Encoding", "gzip")],
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                response = Reply(raw, recognition.API_ROOT + ACCOUNT + "/ai/run/" + recognition.MODEL)
                response.headers = Message()
                for name, value in fields:
                    response.headers[name] = value
                with patch.object(urllib.request.OpenerDirector, "open", return_value=response):
                    with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                        recognition._request_model(CONFIG, [])
                self.assertFalse(caught.exception.retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message)

    def test_unambiguous_provider_http_framing_remains_supported(self):
        from email.message import Message
        raw = json.dumps({"result": {"response": {"ok": True}}}).encode()
        for fields in ([], [("Content-Length", str(len(raw)))],
                       [("Transfer-Encoding", "chunked")],
                       [("Content-Encoding", "identity")]):
            with self.subTest(fields=fields):
                response = Reply(raw, recognition.API_ROOT + ACCOUNT + "/ai/run/" + recognition.MODEL)
                response.headers = Message()
                for name, value in fields:
                    response.headers[name] = value
                with patch.object(urllib.request.OpenerDirector, "open", return_value=response):
                    self.assertEqual(recognition._request_model(CONFIG, []), {"ok": True})

    def test_ambiguous_error_body_cannot_override_http_status(self):
        from email.message import Message
        raw = json.dumps({"errors": [{"code": 3040, "message": TOKEN}]}).encode()
        headers = Message()
        headers["Content-Length"] = str(len(raw))
        headers["Transfer-Encoding"] = "chunked"
        error = urllib.error.HTTPError("https://example.invalid", 429, TOKEN, headers, BytesIO(raw))
        with provider(error=error):
            with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                recognition._request_model(CONFIG, [])
        self.assertFalse(caught.exception.retryable)
        self.assertIn("kvota", caught.exception.user_message)
        self.assertNotIn(TOKEN, caught.exception.user_message)

    def test_protocol_errors_are_redacted_and_retried(self):
        for error in (http.client.IncompleteRead(TOKEN.encode()),
                      http.client.BadStatusLine(TOKEN),
                      http.client.RemoteDisconnected(TOKEN)):
            with self.subTest(kind=type(error).__name__), provider(error=error):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertTrue(caught.exception.retryable)
                self.assertNotIn(TOKEN, caught.exception.user_message + str(caught.exception))

    def test_documented_provider_errors_preserve_manual_fallback(self):
        for status, code, phrase, retryable in (
                (403, 5035, "mokamo plano", False),
                (410, 5028, "nebepalaikomas", False),
                (413, 3006, "per didelė", False),
                (408, 3008, "laikinai", True),
                (403, 5018, "prisijungimas atmestas", False)):
            body = {"errors": [{"code": code, "message": TOKEN}]}
            error = urllib.error.HTTPError("https://example.invalid", status, TOKEN, {},
                                           BytesIO(json.dumps(body).encode()))
            with self.subTest(status=status, code=code), provider(error=error):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertIn(phrase, caught.exception.user_message)
                self.assertNotIn(TOKEN, caught.exception.user_message)
        # API can also report the provider code inside a failed JSON envelope.
        for code, phrase in ((5035, "mokamo plano"), (5028, "nebepalaikomas"), (3006, "per didelė")):
            with self.subTest(code=code), provider(raw={"success": False, "errors": [{"code": code, "message": TOKEN}]}):
                with self.assertRaises(recognition.RecognitionUnavailable) as caught:
                    recognition._request_model(CONFIG, [])
                self.assertFalse(caught.exception.retryable)
                self.assertIn(phrase, caught.exception.user_message)
                self.assertNotIn(TOKEN, caught.exception.user_message)

    def test_probe_sends_only_synthetic_image_and_checks_the_observed_color(self):
        with patch.object(recognition.secrets, "choice", return_value="blue"), provider({"color": "blue"}) as calls:
            self.assertTrue(recognition._vision_probe(CONFIG))
        content = json.loads(calls[0][1].data)["messages"][0]["content"]
        self.assertEqual(len(content), 2)
        raw = base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1])
        with Image.open(BytesIO(raw)) as photo:
            self.assertEqual(photo.size, (192, 192))
            self.assertGreater(photo.getpixel((96, 96))[2], 240)
        for response in ({"ok": True}, {"color": "red"}, {"color": None}):
            with patch.object(recognition.secrets, "choice", return_value="blue"), provider(response):
                self.assertFalse(recognition._vision_probe(CONFIG))

    def test_redirect_handler_never_follows_location(self):
        paths = []

        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302 if self.path == "/start" else 200)
                self.send_header("Location", "/target")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = urllib.request.build_opener(recognition._NoRedirect())
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/start",
                                             headers={"Authorization": "Bearer " + TOKEN})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                opener.open(request, timeout=2)
            caught.exception.close()
            self.assertEqual(paths, ["/start"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_identity_normalization_preserves_lithuanian_without_invented_prices(self):
        value = {**IDENTITY, "name": "  CB\t radijo stotele\u0307  ", "visible_codes": [" TX-1234 ", "TX-1234"],
                 "market": 9999, "quick": 8000, "sources": [{"url": "https://fake.invalid"}]}
        result = recognition.normalize_identity(value)
        self.assertEqual(result["name"], "CB radijo stotelė")
        self.assertEqual(result["visible_codes"], ["TX-1234"])
        self.assertFalse({"market", "quick", "sources"} & result.keys())
        self.assertEqual(recognition.normalize_identity({**IDENTITY, "confidence": {"high": True}})["confidence"], "low")
        invalid = [None, {}, {**IDENTITY, "name": []}, {**IDENTITY, "description": ""},
                   {**IDENTITY, "search_query": "x"}, {**IDENTITY, "name": "x" * 201},
                   {**IDENTITY, "description": "aprašymas\x00"}, {**IDENTITY, "name": "Racija\u202e"},
                   {**IDENTITY, "visible_codes": [None]}, {**IDENTITY, "visible_codes": ["OEM\x7f"]},
                   {**IDENTITY, "uncertainties": ["x"] * 7},
                   {**IDENTITY, "kind": "unknown"}, {**IDENTITY, "kind": None},
                   {**IDENTITY, "kind": ["car", "part"]},
                   {k: v for k, v in IDENTITY.items() if k != "kind"}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                recognition.normalize_identity(value)


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated test database not configured")
class ProviderPostgresTests(unittest.TestCase):
    def setUp(self):
        from psycopg import sql
        self.url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(self.url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
            raise RuntimeError("Refusing non-local test database")
        self.base = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url,
            "AUTO_PARTS_SESSION_SECRET": "synthetic-recognition-secret-" * 3,
            "AUTO_PARTS_PUBLIC_ORIGIN": ORIGIN, "AUTO_PARTS_WEBSITE_PUBLIC": "0",
            "CLOUDFLARE_ACCOUNT_ID": "", "CLOUDFLARE_AUTH_TOKEN": "",
            "CLOUDFLARE_WORKERS_FREE_CONFIRMED": ""})
        self.base.start()
        self.schema = "provider_fixture_" + uuid.uuid4().hex
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        separator = "&" if "?" in self.url else "?"
        self.scope = patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": self.url + separator + "options=-csearch_path%3D" + self.schema})
        self.scope.start()
        store.initialize()
        raw = BytesIO()
        Image.new("RGB", (20, 20), "blue").save(raw, "PNG")
        self.photo = "/api/image/" + store.put_image(raw.getvalue(), "image/png")

    def tearDown(self):
        from psycopg import sql
        self.scope.stop()
        try:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            self.base.stop()

    def connect(self):
        with patch.object(recognition.secrets, "choice", return_value="blue"), provider({"color": "blue"}):
            return recognition.save_configuration(CONNECT)

    def upload(self, hint=""):
        key = str(uuid.uuid4())
        queue.enqueue_details(key, [self.photo], hint)
        return key

    def job(self, key):
        return next(x for x in queue.list_requests(key) if x["id"] == key)

    @contextmanager
    def http(self):
        import auto_parts_api as api
        import auto_parts_auth as auth
        from auto_parts_server import Handler
        token = auth.issue_session()
        api.register_session(token)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def call(data=None, *, authorized=True, origin=ORIGIN, raw=None, path="/api/recognition/config"):
            headers = {"Cookie": "auto_parts_session=" + token} if authorized else {}
            method = "GET" if data is None and raw is None else "POST"
            body = json.dumps(data) if raw is None else raw
            if method == "POST":
                headers.update({"Content-Type": "application/json", "Origin": origin})
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                client.request(method, path, body if method == "POST" else None, headers)
                response = client.getresponse()
                return response.status, json.loads(response.read())
            finally:
                client.close()

        try:
            yield call
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_real_private_config_http_encrypts_and_never_returns_credentials(self):
        with self.http() as call, patch.object(recognition.secrets, "choice", return_value="blue"), provider({"color": "blue"}) as calls:
            self.assertEqual(call(authorized=False)[0], 401)
            self.assertEqual(call(CONNECT, authorized=False)[0], 401)
            self.assertEqual(call(CONNECT, origin="https://foreign.invalid")[0], 403)
            self.assertEqual(call(CONNECT, origin="")[0], 403)
            self.assertEqual(calls, [])
            self.assertFalse(call()[1]["configured"])
            status, configured = call(CONNECT)
            self.assertEqual(status, 200)
            self.assertTrue(configured["configured"])
            self.assertEqual(configured["attempts_today"], 1)
            self.assertEqual(configured["account_hint"], "…cdef")
            self.assertNotIn(TOKEN, json.dumps(configured))
            self.assertNotIn(ACCOUNT, json.dumps(configured))
            with store.connection() as conn:
                encrypted, hint = conn.execute("SELECT encrypted_credentials,account_hint FROM auto_parts_recognition_config").fetchone()
            self.assertNotIn(TOKEN.encode(), bytes(encrypted))
            self.assertNotIn(ACCOUNT.encode(), bytes(encrypted))
            self.assertEqual(hint, "…cdef")
            self.assertEqual(recognition.credentials(), CONFIG)
            for field in ("account_id", "api_token"):
                for bad in (None, 42, False, [], {}):
                    with self.subTest(field=field, bad=bad):
                        self.assertEqual(call({**CONNECT, field: bad})[0], 400)
            for data in ({**CONNECT, "free_plan_confirmed": "true"}, {**CONNECT, "extra": TOKEN}, [], {}):
                self.assertEqual(call(data)[0], 400)
            self.assertEqual(call(raw="{" + TOKEN)[0], 400)
            self.assertEqual(call(raw="[" * 2000)[0], 400)
            self.assertEqual(len(calls), 1)
            self.assertEqual(call({"action": "disconnect"})[0], 200)
            self.assertFalse(call()[1]["configured"])
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.credentials()

    def test_private_host_readiness_is_local_and_never_logs_credentials(self):
        with provider({"color": "blue"}) as calls, self.assertLogs(level="WARNING") as logs:
            self.assertEqual(recognition.log_configuration_readiness(), "not_configured")
            self.assertEqual(calls, [])
            self.assertEqual(recognition.configuration()["attempts_today"], 0)
        self.assertIn("local configuration only; no provider request", " ".join(logs.output))
        self.connect()
        with provider({"color": "blue"}) as calls, self.assertLogs(level="WARNING") as logs:
            self.assertEqual(recognition.log_configuration_readiness(), "configured_saved")
            with patch.dict(os.environ, {"AUTO_PARTS_SESSION_SECRET": "different-synthetic-key-" * 3}):
                self.assertEqual(recognition.log_configuration_readiness(), "invalid_or_unreadable")
            with patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "CLOUDFLARE_AUTH_TOKEN": TOKEN,
                                         "CLOUDFLARE_WORKERS_FREE_CONFIRMED": "1"}):
                self.assertEqual(recognition.log_configuration_readiness(), "configured_host")
            with patch.object(recognition, "configuration", side_effect=RuntimeError(TOKEN)):
                self.assertEqual(recognition.log_configuration_readiness(), "unavailable")
            self.assertEqual(calls, [])
            self.assertEqual(recognition.configuration()["attempts_today"], 1)
        logged = " ".join(logs.output)
        self.assertNotIn(TOKEN, logged)
        self.assertNotIn(ACCOUNT, logged)
        self.assertNotIn("…cdef", logged)

    def test_owner_probe_log_requires_authenticated_action_and_contains_no_credentials(self):
        self.connect()
        with self.http() as call, patch.object(recognition, "_vision_probe", return_value=True):
            with self.assertNoLogs(level="WARNING"):
                self.assertEqual(call({"action": "test"}, authorized=False)[0], 401)
                self.assertEqual(call({"action": "test"}, origin="https://foreign.invalid")[0], 403)
            with self.assertLogs(level="WARNING") as logs:
                self.assertEqual(call({"action": "test"})[0], 200)
                with patch.object(recognition, "_vision_probe", return_value=False):
                    self.assertEqual(call({"action": "test"})[0], 400)
            logged = " ".join(logs.output)
            self.assertIn("owner vision probe: passed", logged)
            self.assertIn("owner vision probe: not_verified", logged)
            self.assertNotIn(TOKEN, logged)
            self.assertNotIn(ACCOUNT, logged)

    def test_owner_can_recheck_existing_connection_without_reentering_credentials(self):
        action = {"action": "test"}
        with self.http() as call, patch.object(recognition.secrets, "choice", return_value="blue"), provider({"color": "blue"}) as calls:
            self.assertEqual(call(action, authorized=False)[0], 401)
            self.assertEqual(call(action, origin="https://foreign.invalid")[0], 403)
            self.assertEqual(call(action)[0], 422)
            self.assertEqual(calls, [])
            self.assertEqual(call(CONNECT)[0], 200)
            status, result = call(action)
            self.assertEqual(status, 200)
            self.assertIs(result["probe_passed"], True)
            self.assertEqual(result["attempts_today"], 2)
            self.assertNotIn(TOKEN, json.dumps(result))
            self.assertNotIn(ACCOUNT, json.dumps(result))
            self.assertEqual(len(calls), 2)
            self.assertEqual(recognition.credentials(), CONFIG)
        with patch.object(recognition, "_vision_probe", return_value=False):
            with self.http() as call:
                self.assertEqual(call(action)[0], 400)
                self.assertTrue(call()[1]["configured"])
        self.assertEqual(recognition.credentials(), CONFIG)

    def test_failed_probe_preserves_key_and_cipher_tampering_fails_closed(self):
        self.connect()
        with provider(error=urllib.error.HTTPError("https://example.invalid", 401, TOKEN, {}, None)):
            with self.http() as call:
                status, result = call({**CONNECT, "api_token": "replacement_fixture_token_987654321"})
                self.assertEqual(status, 422)
                self.assertNotIn(TOKEN, json.dumps(result))
        self.assertEqual(recognition.credentials(), CONFIG)
        self.assertEqual(recognition.configuration()["attempts_today"], 2)
        with patch.object(recognition.secrets, "choice", return_value="blue"), provider({"ok": True}):
            with self.http() as call:
                self.assertEqual(call({**CONNECT, "api_token": "replacement_fixture_token_987654321"})[0], 400)
        self.assertEqual(recognition.credentials(), CONFIG)
        with patch.dict(os.environ, {"AUTO_PARTS_SESSION_SECRET": "rotated-synthetic-key-" * 3}):
            self.assertFalse(recognition.configuration()["configured"])
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.credentials()
        with store.connection() as conn:
            row = conn.execute("SELECT encrypted_credentials FROM auto_parts_recognition_config").fetchone()
            sealed = bytearray(row[0])
            sealed[-1] ^= 1
            conn.execute("UPDATE auto_parts_recognition_config SET encrypted_credentials=%s", (bytes(sealed),))
        self.assertFalse(recognition.configuration()["configured"])
        self.assertTrue(recognition.configuration()["notice"])
        with self.assertRaises(recognition.RecognitionUnavailable):
            recognition.credentials()

    def test_disconnect_during_probe_cannot_restore_revoked_credentials(self):
        for already_connected in (False, True):
            with self.subTest(already_connected=already_connected):
                if already_connected:
                    self.connect()
                def disconnect_while_checking(config):
                    self.assertFalse(recognition.save_configuration({"action": "disconnect"})["configured"])
                    return True
                with patch.object(recognition, "_vision_probe", side_effect=disconnect_while_checking):
                    with self.assertRaisesRegex(ValueError, "pakeistas"):
                        recognition.save_configuration(CONNECT)
                self.assertFalse(recognition.configuration()["configured"])
                with self.assertRaises(recognition.RecognitionUnavailable):
                    recognition.credentials()

    def test_later_successful_connection_wins_over_older_probe(self):
        newer = {**CONNECT, "api_token": "replacement_fixture_token_987654321"}
        def replace_while_checking(config):
            with patch.object(recognition, "_vision_probe", return_value=True):
                self.assertTrue(recognition.save_configuration(newer)["configured"])
            return True
        with patch.object(recognition, "_vision_probe", side_effect=replace_while_checking):
            with self.assertRaisesRegex(ValueError, "pakeistas"):
                recognition.save_configuration(CONNECT)
        self.assertEqual(recognition.credentials()["token"], newer["api_token"])

    def test_invalid_host_configuration_does_not_fall_back_to_saved_account(self):
        self.connect()
        with patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "invalid-host-id"}):
            config = recognition.configuration()
            self.assertTrue(config["managed_by_host"])
            self.assertFalse(config["configured"])
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.credentials()
            with self.assertRaises(ValueError):
                recognition.save_configuration({"action": "disconnect"})
        with patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_AUTH_TOKEN": TOKEN,
                                     "CLOUDFLARE_WORKERS_FREE_CONFIRMED": "1"}):
            self.assertEqual(recognition.credentials()["account_id"], "a" * 32)
            self.assertTrue(recognition.configuration()["managed_by_host"])
            with self.assertRaises(ValueError):
                recognition.save_configuration(CONNECT)
        self.assertEqual(recognition.credentials(), CONFIG)

    def test_unconfirmed_host_plan_blocks_provider_without_fallback_or_consuming_attempts(self):
        self.connect()
        for flag in ("", "0", "true", "yes", " 1 "):
            with self.subTest(flag=flag), patch.dict(os.environ, {
                    "CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_AUTH_TOKEN": TOKEN,
                    "CLOUDFLARE_WORKERS_FREE_CONFIRMED": flag}), provider({"color": "blue"}) as calls:
                config = recognition.configuration()
                self.assertTrue(config["managed_by_host"])
                self.assertFalse(config["configured"])
                self.assertIn("Workers Free", config["notice"])
                self.assertEqual(config["account_hint"], "")
                self.assertNotIn(TOKEN, json.dumps(config))
                with self.assertRaises(recognition.RecognitionUnavailable):
                    recognition.recognise({"previews": []})
                self.assertEqual(calls, [])
                self.assertEqual(recognition.configuration()["attempts_today"], 1)
        self.assertEqual(recognition.credentials(), CONFIG)

    def test_atomic_daily_limit_includes_connection_probes(self):
        def attempt(_):
            try:
                recognition._reserve_attempt()
                return True
            except recognition.RecognitionUnavailable:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 8)
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_recognition_usage SET attempts=58")
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 2)
        self.assertEqual(recognition.configuration()["attempts_today"], recognition.DAILY_ATTEMPTS)
        with provider({"color": "blue"}) as calls, self.assertRaises(recognition.RecognitionUnavailable):
            recognition.save_configuration(CONNECT)
        self.assertEqual(calls, [])
        # A partial additive migration is repaired, rather than silently failing.
        with store.connection() as conn:
            conn.execute("DROP TABLE auto_parts_recognition_usage")
        self.assertEqual(recognition.configuration()["attempts_today"], 0)

    def test_real_recognition_keeps_identity_when_low_confidence_or_no_prices(self):
        self.connect()
        for confidence in ("low", "high"):
            key = self.upload()
            output = {**IDENTITY, "confidence": confidence, "market": 99999, "quick": 80000}
            with provider(output), patch("ddgs.DDGS.text", return_value=[]) as search:
                self.assertTrue(queue.process_recognition(recognition.recognise))
                if confidence == "low":
                    search.assert_not_called()
            job = self.job(key)
            self.assertEqual(job["recognition"]["state"], "ready")
            self.assertEqual(job["draft"]["name"], IDENTITY["name"])
            self.assertEqual(job["draft"]["description"], IDENTITY["description"])
            self.assertIsNone(job["draft"]["market"])
            self.assertIsNone(job["draft"]["quick"])
            self.assertEqual(job["draft"]["pricing_state"], "needs_price")
            self.assertIsInstance(job["draft"]["confidence"], float)
            self.assertEqual(store.list_items(), [])

    def test_real_identity_and_original_pages_produce_editable_twenty_percent_suggestion(self):
        self.connect()
        key = self.upload("Savininko testinė pastaba")
        # An owner-supplied identity now starts private manual search only.
        # Exercise the provider path after an explicit recognition request.
        job = self.job(key)
        self.assertIsNone(job["recognition"])
        self.assertEqual(job["search"]["state"], "queued")
        retry = queue.enqueue_recognition(key, job["edit_revision"])
        self.assertEqual(retry["recognition"]["hint"], "Savininko testinė pastaba")
        self.assertIsNone(self.job(key)["search"])
        urls = ["https://www.skelbiu.lt/skelbimai/president-teddy-ii-12345678.html",
                "https://www.varle.lt/radijo-rysio-iranga/president-teddy-ii--87654321.html"]

        def fetch(url, deadline, *, permission=None):
            self.assertIsNotNone(permission)
            permission()
            offer = {"@type": "Product", "name": IDENTITY["name"], "offers": {
                "@type": "Offer", "price": 130 if url == urls[0] else 150,
                "priceCurrency": "EUR", "availability": "https://schema.org/InStock",
                "itemCondition": "https://schema.org/UsedCondition"}}
            return url, "<h1>" + IDENTITY["name"] + '</h1><script type="application/ld+json">' + json.dumps(offer) + "</script>"

        # Patch the concrete class, not ddgs's first-import lazy proxy, so this
        # isolated test cannot accidentally perform a real search.
        with provider({**IDENTITY, "market": 99999}) as calls, \
             patch("ddgs.ddgs.DDGS.text", return_value=[{"href": url} for url in urls]) as search, \
             patch("auto_parts_market._fetch_page", side_effect=fetch):
            self.assertTrue(queue.process_recognition(recognition.recognise))
            search.assert_called()
        draft = self.job(key)["draft"]
        self.assertEqual((draft["market"], draft["quick"]), (140, 112))
        self.assertEqual(draft["pricing_state"], "priced")
        self.assertEqual(len(draft["sources"]), 2)
        self.assertEqual(store.list_items(), [])
        payload = json.loads(calls[0][1].data)
        self.assertEqual(len(payload["messages"]), 2)
        images = [part for part in payload["messages"][1]["content"] if part["type"] == "image_url"]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("/api/image/", json.dumps(payload))
        self.assertNotIn(key, json.dumps(payload))

    def test_manual_override_does_not_inherit_automatic_quote_evidence(self):
        for changed in ({"market": 120, "quick": 96}, {"description": "Kita komplektacija"}):
            with self.subTest(changed=changed):
                key = self.upload()
                claim = queue.claim_recognition(key)
                offers = [RecognitionDraftEvidenceTests.offer("https://example.lt/used/president-teddy-ii")]
                self.assertTrue(queue.finish_recognition(key, claim["token"], dict(
                    name=IDENTITY["name"], description=IDENTITY["description"],
                    sources=offers, condition="used_unknown", confidence=0.9, market=100, pricing_state="ready")))
                job = self.job(key)
                draft = job["draft"]
                self.assertTrue(draft["sources"])
                same = {field: draft[field] for field in ("name", "description", "market", "quick")}
                same["edit_revision"] = job["edit_revision"]
                saved = queue.save_draft(key, same)
                self.assertEqual(saved["draft"]["sources"], draft["sources"])
                revised = queue.save_draft(key, {**same, **changed, "edit_revision": saved["edit_revision"]})
                self.assertEqual(revised["draft"]["sources"], [])
                self.assertFalse(revised["draft"].get("reviewed_by_admin", False))
                self.assertEqual(store.list_items(), [])

    def test_approval_edits_cannot_inherit_evidence_for_a_different_quote(self):
        for changed in ({}, {"market": 120, "quick": 96},
                        {"name": "Kitas modelis"}, {"description": "Kita komplektacija"}):
            with self.subTest(changed=changed):
                key = self.upload()
                claim = queue.claim_recognition(key)
                offers = [RecognitionDraftEvidenceTests.offer("https://example.lt/used/president-teddy-ii")]
                self.assertTrue(queue.finish_recognition(key, claim["token"], dict(
                    name=IDENTITY["name"], description=IDENTITY["description"],
                    sources=offers, condition="used_unknown", confidence=0.9, market=100, pricing_state="ready")))
                job = self.job(key)
                draft = job["draft"]
                self.assertTrue(draft["sources"])
                approval = {field: draft[field] for field in ("review_id", "name", "description", "market", "quick")}
                approval.update(changed, edit_revision=job["edit_revision"])
                self.assertFalse(store.approve_valuation(key, approval)["duplicate"])
                self.assertTrue(store.approve_valuation(key, approval)["duplicate"])
                item = next(item for item in store.list_items() if item["id"] == key)
                self.assertEqual(item["sources"], [] if changed else draft["sources"])
                if "name" in changed or "description" in changed:
                    self.assertIsNone(item["suggested_market"])
                    self.assertIsNone(item["suggested_quick"])
                    self.assertEqual(item["suggestion_pricing_state"], "needs_price")
                else:
                    self.assertEqual(item["suggested_market"], 100)
                    self.assertEqual(item["suggested_quick"], 80)
                self.assertEqual(item["market"], approval["market"])
                self.assertEqual(item["quick"], approval["quick"])

    def test_explicit_recognition_with_short_hint_reaches_provider_pipeline_draft_and_owner_approval(self):
        self.connect()
        key = str(uuid.uuid4())
        upload = {"request_id": key, "photo": self.photo, "photos": [self.photo],
                  "hint": "CB", "mode": "recognition"}
        url = "https://example.lt/used/president-teddy-ii"
        offer = {"@type": "Product", "name": IDENTITY["name"], "offers": {
            "@type": "Offer", "price": 110, "priceCurrency": "EUR",
            "availability": "https://schema.org/InStock", "itemCondition": "https://schema.org/UsedCondition"}}
        page = '<h1>' + IDENTITY["name"] + '</h1><script type="application/ld+json">' + json.dumps(offer) + '</script>'
        with self.http() as call:
            self.assertEqual(call(upload, path="/api/valuation-requests", authorized=False)[0], 401)
            self.assertEqual(call(upload, path="/api/valuation-requests", origin="https://foreign.invalid")[0], 403)
            status, queued = call(upload, path="/api/valuation-requests")
            self.assertEqual(status, 202)
            self.assertEqual((queued["mode"], queued["status"], queued["recognition"]["hint"]), ("recognition", "pending", "CB"))
            self.assertNotIn("search", queued)
            self.assertEqual(queued["identity"], {"name": "CB", "description": ""})
            self.assertIsNone(self.job(key)["draft"])
            self.assertFalse(queue.process_async_search(lambda _: self.fail("Recognition action started manual lookup")))
            with provider(IDENTITY) as calls, patch("ddgs.ddgs.DDGS.text", return_value=[{"href": url}]), \
                 patch("auto_parts_market._fetch_page", return_value=(url, page)):
                self.assertTrue(queue.process_recognition(recognition.recognise))
            self.assertEqual(len(calls), 1)
            sent = json.loads(calls[0][1].data)
            self.assertIn("CB", sent["messages"][1]["content"][0]["text"])
            job = self.job(key)
            draft = job["draft"]
            self.assertEqual(draft["description"], IDENTITY["description"])
            self.assertEqual((draft["market"], draft["quick"]), (110, 88))
            self.assertTrue(draft["preliminary"])
            self.assertEqual(store.list_items(), [])
            approval = {field: draft[field] for field in ("review_id", "name", "description", "market", "quick")}
            approval["edit_revision"] = job["edit_revision"]
            endpoint = "/api/valuation-requests/" + key + "/approve"
            self.assertEqual(call(approval, path=endpoint)[0], 201)
            self.assertEqual(call(approval, path=endpoint)[0], 200)
            self.assertEqual(len(store.list_items()), 1)
            self.assertEqual(store.list_items()[0]["description"], IDENTITY["description"])
            self.assertEqual((store.list_items()[0]["market"], store.list_items()[0]["quick"]), (110, 88))

    def test_explicit_search_needs_name_and_invalid_modes_do_no_photo_processing(self):
        from auto_parts_server import price_results
        data = {"request_id": str(uuid.uuid4()), "photo": self.photo, "photos": [self.photo], "hint": "CB"}
        with self.http() as call, patch.object(queue, "preview", wraps=queue.preview) as preview, provider(IDENTITY) as calls:
            for mode in (None, True, 1, [], {}, "", "manual", "Recognition"):
                self.assertEqual(call(dict(data, mode=mode), path="/api/valuation-requests")[0], 400)
            for hint in ("", "A", "CB"):
                self.assertEqual(call(dict(data, mode="search", hint=hint), path="/api/valuation-requests")[0], 400)
            self.assertEqual(call(dict(data, mode="recognition", hint="a" * 201), path="/api/valuation-requests")[0], 400)
            preview.assert_not_called()
            self.assertEqual(queue.list_requests(), [])
            status, queued = call(dict(data, mode="search", hint="President Teddy II"), path="/api/valuation-requests")
            self.assertEqual(status, 202)
            self.assertEqual((queued["mode"], queued["status"], queued["search"]["state"]), ("search", "needs_review", "queued"))
            self.assertNotIn("recognition", queued)
            self.assertFalse(queue.process_recognition(recognition.recognise))
            with patch("ddgs.ddgs.DDGS.text", return_value=[]):
                self.assertTrue(queue.process_async_search(price_results))
            job = self.job(data["request_id"])
            self.assertIsNone(job["recognition"])
            self.assertIsNone(job["draft"])
            self.assertEqual(job["identity"]["description"], "")
            self.assertEqual(job["search"]["state"], "needs_review")
            self.assertEqual(calls, [])
            # Short orientation hints are valid for recognition, not manual
            # model searches. The account remains unconfigured in this test.
            for hint in ("A", "A4", "CB", ""):
                upload = dict(data, request_id=str(uuid.uuid4()), mode="recognition", hint=hint)
                status, queued = call(upload, path="/api/valuation-requests")
                self.assertEqual(status, 202)
                self.assertEqual(queued["recognition"]["hint"], hint)
                self.assertNotIn("search", queued)
        self.assertEqual(store.list_items(), [])

    def test_unconfigured_photo_only_capture_is_private_and_never_queued_for_provider(self):
        key = str(uuid.uuid4())
        data = {"request_id": key, "photo": self.photo, "photos": [self.photo],
                "hint": "", "mode": "private_photo"}
        with self.http() as call, provider(IDENTITY) as calls:
            self.assertEqual(call(data, path="/api/valuation-requests", authorized=False)[0], 401)
            self.assertEqual(call(data, path="/api/valuation-requests", origin="https://foreign.invalid")[0], 403)
            status, queued = call(data, path="/api/valuation-requests")
            self.assertEqual(status, 202)
            self.assertEqual((queued["mode"], queued["status"]), ("private_photo", "needs_review"))
            self.assertIn("OEM", queued["note"])
            self.assertNotIn("recognition", queued)
            self.assertNotIn("search", queued)
            self.assertNotIn("draft", queued)
            self.assertEqual(call(data, path="/api/valuation-requests")[1], queued)
            self.assertEqual(call(dict(data, mode="recognition"), path="/api/valuation-requests")[0], 409)
            self.assertEqual(call(path="/api/valuation-requests", authorized=False)[0], 401)
            job = self.job(key)
            self.assertEqual(job["photo"], self.photo)
            self.assertIsNone(job["identity"])
            self.assertIsNone(job["draft"])
            self.assertIsNone(job["recognition"])
            self.assertIsNone(job["search"])
            self.assertIn("OEM", job["note"])
            self.assertFalse(queue.process_recognition(recognition.recognise))
            self.assertFalse(queue.process_async_search(lambda _: self.fail("Private photo started lookup")))
            with store.connection() as conn:
                self.assertIsNone(queue.reserve_export_candidate(conn))
            self.assertEqual(calls, [])
            self.assertEqual(len(queue.list_requests()), 1)
            self.assertEqual(store.list_items(), [])

    def test_explicit_upload_retry_binds_mode_hint_and_survives_later_owner_edits(self):
        data = {"request_id": str(uuid.uuid4()), "photo": self.photo, "photos": [self.photo],
                "hint": "CB", "mode": "recognition"}
        with self.http() as call:
            status, first = call(data, path="/api/valuation-requests")
            self.assertEqual(status, 202)
            status, retry = call(dict(data, hint="  CB  "), path="/api/valuation-requests")
            self.assertEqual(status, 202)
            self.assertEqual(retry["recognition"]["job_id"], first["recognition"]["job_id"])
            for update in ({"hint": "Kitas modelis"}, {"mode": "search", "hint": "President"}):
                self.assertEqual(call(dict(data, **update), path="/api/valuation-requests")[0], 409)
            legacy_retry = {key: value for key, value in data.items() if key != "mode"}
            legacy_retry["hint"] = "CB racija"  # An omitted-mode search still requires three characters.
            self.assertEqual(call(legacy_retry, path="/api/valuation-requests")[0], 409)
            proposal = {"name": "Savininko patikslinta prekė", "description": "Tikras savininko pataisymas.",
                        "market": None, "quick": None, "edit_revision": 0}
            endpoint = "/api/valuation-requests/" + data["request_id"] + "/draft"
            self.assertEqual(call(proposal, path=endpoint)[0], 200)
            status, retried_after_save = call(data, path="/api/valuation-requests")
            self.assertEqual(status, 202)
            self.assertEqual(retried_after_save["draft"]["name"], proposal["name"])
            self.assertNotIn("recognition", retried_after_save)
            self.assertNotIn("search", retried_after_save)
            self.assertEqual(retried_after_save["mode"], "recognition")
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT upload_intent FROM auto_parts_valuation_queue WHERE id=%s",
                                          (data["request_id"],)).fetchone()[0], {"mode": "recognition", "hint": "CB"})
        self.assertEqual(len(queue.list_requests()), 1)
        self.assertEqual(store.list_items(), [])

    def test_one_exact_local_offer_reaches_the_editable_draft_as_preliminary(self):
        self.connect()
        key = self.upload()
        identity = {**IDENTITY, "name": "Sepura SCC3 valdymo pultas",
                    "search_query": "Sepura SCC3 control head", "confidence": "medium"}
        url = "https://example.lt/used/sepura-scc3-control-head"
        offer = {"@type": "Product", "name": "Sepura SCC3 control head", "offers": {
            "@type": "Offer", "price": 110, "priceCurrency": "EUR",
            "availability": "https://schema.org/InStock", "itemCondition": "https://schema.org/UsedCondition"}}
        page = '<h1>Sepura SCC3 control head</h1><script type="application/ld+json">' + json.dumps(offer) + "</script>"
        with provider(identity), patch("ddgs.DDGS.text", return_value=[{"href": url}]), \
             patch("auto_parts_market._fetch_page", return_value=(url, page)):
            self.assertTrue(queue.process_recognition(recognition.recognise))
        draft = self.job(key)["draft"]
        self.assertEqual((draft["market"], draft["quick"]), (110, 88))
        self.assertTrue(draft["preliminary"])
        self.assertEqual(draft["comparable_count"], 1)
        self.assertIn("Preliminari", draft["notice"])
        self.assertEqual(draft["sources"][0]["url"], url)
        self.assertEqual(store.list_items(), [])

    def test_unverified_links_cannot_become_automatic_prices(self):
        self.connect()
        for sources in ([{"url": "https://example.com/item", "price": 110}],
                        [{"url": "https://example.com/one", "price": 100},
                         {"url": "https://example.net/two", "price": 120}]):
            key = self.upload()
            candidate = {"market": 110, "quick": 88, "sources": sources, "pricing_state": "ready",
                         "preliminary": True, "comparable_count": 1}
            with provider(IDENTITY), patch("auto_parts_market.estimate", return_value=candidate):
                self.assertTrue(queue.process_recognition(recognition.recognise))
            self.assertIsNone(self.job(key)["draft"]["market"])
            self.assertIsNone(self.job(key)["draft"]["quick"])
        self.assertEqual(store.list_items(), [])

    def test_rejected_or_changed_claim_during_preview_does_not_send_photos(self):
        self.connect()
        for action in ("reject", "manual"):
            with self.subTest(action=action):
                key = self.upload()
                claim = queue.claim_recognition(key)
                original = queue.preview
                def cancel_during_preview(raw):
                    if action == "reject":
                        queue.reject(key, expected_revision=claim["edit_revision"])
                    else:
                        queue.enqueue_search(key, "Savininko modelis", "", expected_revision=claim["edit_revision"])
                    return original(raw)
                with patch.object(queue, "preview", side_effect=cancel_during_preview), provider(IDENTITY) as calls:
                    with self.assertRaises(recognition.RecognitionUnavailable):
                        recognition.recognise(claim)
                self.assertEqual(calls, [])
                self.assertFalse(queue.recognition_claim_current(claim))
        self.assertEqual(store.list_items(), [])

    def test_disconnected_account_during_preview_does_not_send_photos(self):
        self.connect()
        key = self.upload()
        claim = queue.claim_recognition(key)
        original = queue.preview
        def disconnect_during_preview(raw):
            recognition.save_configuration({"action": "disconnect"})
            return original(raw)
        with patch.object(queue, "preview", side_effect=disconnect_during_preview), provider(IDENTITY) as calls:
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.recognise(claim)
        self.assertEqual(calls, [])
        self.assertFalse(recognition.configuration()["configured"])
        self.assertEqual(store.list_items(), [])

    def test_rejection_during_quota_accounting_does_not_send_photos(self):
        self.connect()
        key = self.upload()
        claim = queue.claim_recognition(key)
        reserve = recognition._reserve_attempt
        def reserve_and_reject():
            reserve()
            queue.reject(key, expected_revision=claim["edit_revision"])
        with patch.object(recognition, "_reserve_attempt", side_effect=reserve_and_reject), provider(IDENTITY) as calls:
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.recognise(claim)
        self.assertEqual(calls, [])
        self.assertFalse(queue.recognition_claim_current(claim))
        self.assertEqual(store.list_items(), [])

    def test_cancelled_recognition_response_does_not_start_market_search(self):
        self.connect()
        for action in ("reject", "manual", "disconnect"):
            with self.subTest(action=action):
                key = self.upload()
                claim = queue.claim_recognition(key)
                def respond(config, messages):
                    if action == "reject":
                        queue.reject(key, expected_revision=claim["edit_revision"])
                    elif action == "manual":
                        queue.enqueue_search(key, "Savininko modelis", "", expected_revision=claim["edit_revision"])
                    else:
                        recognition.save_configuration({"action": "disconnect"})
                    return IDENTITY
                with patch.object(recognition, "_request_model", side_effect=respond) as request, \
                     patch("auto_parts_market.estimate") as estimate:
                    with self.assertRaises(recognition.RecognitionUnavailable):
                        recognition.recognise(claim)
                    request.assert_called_once()
                    estimate.assert_not_called()
        self.assertEqual(store.list_items(), [])

    def test_rejection_during_market_lookup_prevents_original_page_requests(self):
        self.connect()
        key = self.upload()
        claim = queue.claim_recognition(key)
        lock = threading.Lock()
        cancelled = []
        def lookup(query, deadline, *, permission=None):
            # Mirror the provider's guarded dispatch signature. Cancellation must
            # occur inside the simulated lookup, not be masked by a TypeError.
            self.assertIsNotNone(permission)
            permission()
            with lock:
                if not cancelled:
                    queue.reject(key, expected_revision=claim["edit_revision"])
                    cancelled.append(True)
            return [{"href": "https://www.skelbiu.lt/skelbimai/radija-12345678.html"}]
        with provider(IDENTITY), patch("auto_parts_market._lookup", side_effect=lookup), \
             patch("auto_parts_market._fetch_page") as fetch:
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.recognise(claim)
            fetch.assert_not_called()
        self.assertEqual(cancelled, [True])
        self.assertFalse(queue.recognition_claim_current(claim))
        self.assertEqual(store.list_items(), [])

    def test_legacy_preview_metadata_never_leaves_for_recognition_provider(self):
        self.connect()
        marker = b"private_fixture_metadata"
        exif = Image.Exif()
        exif[270] = marker.decode()
        exif[274] = 6
        source = BytesIO()
        Image.new("RGB", (96, 48), "red").save(source, "JPEG", exif=exif,
                                               comment=marker)
        raw = source.getvalue() + marker
        self.assertIn(marker, raw)
        for encoded in (queue.preview(raw), base64.b64encode(raw).decode()):
            with self.subTest(legacy=encoded != queue.preview(raw)), \
                 provider({**IDENTITY, "confidence": "low"}) as calls:
                result = recognition.recognise({"previews": [encoded]})
                self.assertIsNone(result["market"])
                self.assertEqual(len(calls), 1)
                content = json.loads(calls[0][1].data)["messages"][1]["content"]
                sent = base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1])
                self.assertNotIn(marker, sent)
                self.assertLessEqual(len(sent), 45000)
                with Image.open(BytesIO(sent)) as image:
                    self.assertEqual(image.size, (48, 96))
                    self.assertFalse(image.getexif())
                    self.assertNotIn("comment", image.info)
                    self.assertNotIn("icc_profile", image.info)
                    self.assertNotIn("xmp", image.info)
        self.assertEqual(store.list_items(), [])

    def test_invalid_preview_and_model_schema_fail_without_exposing_raw_response(self):
        self.connect()
        for previews in ([], [None], ["not-base64"], [base64.b64encode(b"\xff\xd8" + TOKEN.encode()).decode()]):
            with self.subTest(previews=previews), provider(IDENTITY) as calls:
                with self.assertRaises(recognition.RecognitionUnavailable):
                    recognition.recognise({"previews": previews})
                self.assertEqual(calls, [])
        key = self.upload()
        with provider({"name": TOKEN, "description": None}):
            self.assertTrue(queue.process_recognition(recognition.recognise))
        job = self.job(key)
        self.assertEqual(job["recognition"]["state"], "error")
        self.assertNotIn(TOKEN, json.dumps(job))
        self.assertEqual(store.list_items(), [])

    def test_recognition_retry_rebuilds_from_original_not_legacy_preview(self):
        self.connect()
        key = self.upload()
        old_preview = BytesIO()
        Image.new("RGB", (20, 20), "red").save(old_preview, "JPEG", quality=30)
        stale = base64.b64encode(old_preview.getvalue()).decode()
        with store.connection() as conn:
            conn.execute("UPDATE auto_parts_valuation_queue SET previews=%s::jsonb WHERE id=%s",
                         (json.dumps([stale]), key))
        first = queue.claim_recognition(key)
        self.assertTrue(queue.finish_recognition(key, first["token"], error="Provider unavailable"))
        queue.enqueue_recognition(key, self.job(key)["edit_revision"])
        expected = queue.preview(store.get_image(self.photo.rsplit("/", 1)[-1])[1])
        with provider({**IDENTITY, "confidence": "low"}) as calls:
            self.assertTrue(queue.process_recognition(recognition.recognise))
        self.assertEqual(len(calls), 1)
        message = json.loads(calls[0][1].data)["messages"][1]["content"]
        sent = message[1]["image_url"]["url"].split(",", 1)[1]
        self.assertEqual(sent, expected)
        self.assertNotEqual(sent, stale)
        with Image.open(BytesIO(base64.b64decode(sent))) as image:
            self.assertGreater(image.getpixel((10, 10))[2], 200)
            self.assertFalse(image.getexif())
        self.assertEqual(store.list_items(), [])

    def test_missing_original_never_sends_stale_preview(self):
        self.connect()
        key = self.upload()
        claim = queue.claim_recognition(key)
        with patch.object(store, "get_image", return_value=None), provider(IDENTITY) as calls:
            with self.assertRaises(recognition.RecognitionUnavailable):
                recognition.recognise(claim)
        self.assertEqual(calls, [])
        self.assertEqual(store.list_items(), [])

    def test_recognition_retry_does_not_reuse_model_guess_as_owner_hint(self):
        for hint in ("", "CB"):
            key = str(uuid.uuid4())
            queue.enqueue_details(key, [self.photo], hint, mode="recognition")
            claim = queue.claim_recognition(key)
            self.assertEqual(claim["hint"], hint)
            self.assertTrue(queue.finish_recognition(key, claim["token"], {
                "name": "Nepatikrintas modelio spėjimas", "description": "Testas",
                "confidence": 0.6, "market": None, "quick": None, "sources": [],
                "pricing_state": "needs_price"}))
            # Simulate the legacy retry storing a model guess as its hint.
            with store.connection() as conn:
                conn.execute("""UPDATE auto_parts_valuation_queue SET recognition_payload=
                    recognition_payload || '{"hint":"Ankstesnis spėjimas"}'::jsonb WHERE id=%s""", (key,))
            retry = queue.enqueue_recognition(key, self.job(key)["edit_revision"])
            self.assertEqual(retry["recognition"]["hint"], hint)
            second = queue.claim_recognition(key)
            self.assertEqual(second["hint"], hint)
            self.assertTrue(queue.finish_recognition(key, second["token"], error="Provider unavailable"))
            self.assertEqual(self.job(key)["draft"]["name"], "Nepatikrintas modelio spėjimas")
            edited = queue.edit_identity(key, "Savininko patikslintas modelis", "",
                                         expected_revision=self.job(key)["edit_revision"])
            retry = queue.enqueue_recognition(key, edited["edit_revision"])
            self.assertEqual(retry["recognition"]["hint"], "Savininko patikslintas modelis")
            third = queue.claim_recognition(key)
            self.assertEqual(third["hint"], "Savininko patikslintas modelis")
            self.assertTrue(queue.finish_recognition(key, third["token"], error="Provider unavailable"))
            self.assertEqual(store.list_items(), [])

    def test_recognition_retry_preserves_private_draft_on_terminal_failure(self):
        key = self.upload()
        original = queue.save_draft(key, {"name": "Savininko detalė", "description": "Patikrinta",
            "market": 100, "quick": 80, "edit_revision": 0, "kind": "part",
            "purchase_cost": 35, "purchased_on": "2026-01-01"})
        retry = queue.enqueue_recognition(key, original["edit_revision"])
        self.assertNotIn("prior_draft", retry["recognition"])
        self.assertEqual(queue.enqueue_recognition(key, retry["edit_revision"]), retry)
        self.assertIsNone(self.job(key)["draft"])
        self.assertNotIn("prior_draft", self.job(key)["recognition"])
        repeated = queue.enqueue_details(key, [self.photo])
        self.assertNotIn("prior_draft", repeated["recognition"])
        claim = queue.claim_recognition(key)
        self.assertTrue(queue.finish_recognition(key, claim["token"], error="Provider unavailable"))
        restored = self.job(key)
        self.assertEqual(restored["status"], "ready")
        self.assertEqual(restored["draft"], original["draft"])
        self.assertTrue(restored["recognition"]["restored_draft"])
        self.assertNotIn("prior_draft", restored["recognition"])
        self.assertEqual(store.list_items(), [])

    def test_recognition_retry_recovers_draft_after_expired_final_lease(self):
        key = self.upload()
        original = queue.save_draft(key, {"name": "Savininko detalė", "description": "",
            "market": 70, "quick": 56, "edit_revision": 0})
        queue.enqueue_recognition(key, original["edit_revision"])
        queue.claim_recognition(key)
        with store.connection() as conn:
            conn.execute("""UPDATE auto_parts_valuation_queue SET recognition_payload=
                recognition_payload || '{"attempts":3,"started_at":0}'::jsonb WHERE id=%s""", (key,))
        self.assertIsNone(queue.claim_recognition(key))
        restored = self.job(key)
        self.assertEqual(restored["draft"], original["draft"])
        self.assertTrue(restored["recognition"]["restored_draft"])
        self.assertEqual(store.list_items(), [])

    def test_successful_recognition_retry_keeps_factual_acquisition_cost(self):
        key = self.upload()
        original = queue.save_draft(key, {"name": "Savininko detalė", "description": "",
            "market": 70, "quick": 56, "edit_revision": 0, "kind": "part",
            "purchase_cost": 35, "purchased_on": "2026-01-01"})
        queue.enqueue_recognition(key, original["edit_revision"])
        claim = queue.claim_recognition(key)
        self.assertTrue(queue.finish_recognition(key, claim["token"], {"name": "Patikslinta detalė",
            "description": "Patikslintas aprašymas", "confidence": 0.6,
            "market": None, "quick": None, "sources": [], "pricing_state": "needs_price"}))
        updated = self.job(key)
        self.assertEqual(updated["draft"]["name"], "Patikslinta detalė")
        self.assertEqual(updated["draft"]["purchase_cost_cents"], 3500)
        self.assertEqual(updated["draft"]["purchased_on"], "2026-01-01")
        self.assertIsNone(updated["draft"]["market"])
        self.assertNotIn("prior_draft", updated["recognition"])
        self.assertEqual(store.list_items(), [])

    def test_worker_services_both_queues_and_unconfigured_jobs_finish_with_clear_error(self):
        from auto_parts_server import run_private_search_worker, run_private_recognition_worker, wake_private_workers
        keys = [self.upload() for _ in range(3)]
        manual = self.upload()
        queue.enqueue_search(manual, "Testinė savininko pasirinkta detalė", "", expected_revision=0)
        remaining_at_search = []

        def search(*args, **kwargs):
            remaining_at_search.append(sum(self.job(key)["recognition"]["state"] == "pending" for key in keys))
            return []

        stop = threading.Event()
        workers = [threading.Thread(target=target, args=(stop,), daemon=True)
                   for target in (run_private_search_worker, run_private_recognition_worker)]
        with provider(IDENTITY) as calls, patch("ddgs.ddgs.DDGS.text", side_effect=search):
            try:
                deadline = time.monotonic() + 6
                # Startup now runs independent workers. Keep the fixture's
                # recognition jobs pending until manual search finishes, so
                # the existing non-starvation assertion is not a CPU race.
                # Both real workers run; no queue/provider behavior is replaced.
                with store.connection() as conn:
                    conn.execute("SELECT id FROM auto_parts_valuation_queue WHERE id=ANY(%s::uuid[]) FOR UPDATE", (keys,)).fetchall()
                    for worker in workers:
                        worker.start()
                    while time.monotonic() < deadline:
                        if self.job(manual).get("search", {}).get("state") == "needs_review":
                            break
                        stop.wait(.03)
                    else:
                        self.fail("Manual search did not finish while recognition jobs were pending")
                wake_private_workers()
                while time.monotonic() < deadline:
                    if all(self.job(key)["recognition"]["state"] == "error" for key in keys) and self.job(manual).get("search", {}).get("state") == "needs_review":
                        break
                    stop.wait(.03)
                else:
                    self.fail("Worker did not finish both durable queues")
            finally:
                stop.set()
                wake_private_workers()
                for worker in workers:
                    if worker.ident is not None:
                        worker.join(6)
            self.assertTrue(all(not worker.is_alive() for worker in workers))
            self.assertEqual(calls, [])
        self.assertTrue(remaining_at_search)
        self.assertGreater(min(remaining_at_search), 0)
        for key in keys:
            self.assertIn("neprijungtas", self.job(key)["recognition"]["error"])
        self.assertEqual(store.list_items(), [])


if __name__ == "__main__":
    unittest.main()
