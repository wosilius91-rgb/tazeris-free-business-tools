"""Real image conversion and HTTP privacy checks; all inventory photos synthetic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
from io import BytesIO
import os
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, ImageCms, ImageFile, ImageOps

import auto_parts_image_delivery as delivery
import auto_parts_api as api
import auto_parts_storage as store
import auto_parts_website as website


def encoded(image, mime="image/png", **options):
    output = BytesIO()
    image.save(output, {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}[mime], **options)
    return mime, output.getvalue()


class ImageDeliveryTests(unittest.TestCase):
    def setUp(self):
        delivery._CACHE.clear()
        self.addCleanup(delivery._CACHE.clear)
        self.exists = patch.object(store, "image_exists", return_value=True)
        self.exists.start()
        self.addCleanup(self.exists.stop)

    def test_large_photo_is_smaller_original_exact_and_native_jpeg_decode_reduced(self):
        # Noise gives this generated photograph-like fixture enough detail that
        # a compressed source is materially larger than its mobile thumbnail.
        with Image.effect_noise((3200, 2400), 55).convert("RGB") as fixture:
            mime, raw = encoded(fixture, "image/jpeg", quality=93)
        self.assertLessEqual(len(raw), store.MAX_IMAGE)
        key = hashlib.sha256(raw).hexdigest()
        native_sizes = []
        original_load = ImageFile.ImageFile.load
        def loaded(image, *args, **kwargs):
            if image.format == "JPEG":
                native_sizes.append(image.size)
            return original_load(image, *args, **kwargs)
        with patch.object(store, "get_image", return_value=(mime, raw)) as lookup, \
             patch.object(ImageFile.ImageFile, "load", loaded):
            for width in (480, 960):
                result_mime, result = delivery.photo_response(key, "w=" + str(width), authorized=True)
                self.assertEqual(result_mime, "image/webp")
                self.assertLess(len(result), len(raw) / 4)
                with Image.open(BytesIO(result)) as preview:
                    self.assertEqual(preview.size, (width, width * 3 // 4))
                self.assertEqual(delivery.photo_response(key, "w=" + str(width), authorized=True), (result_mime, result))
            self.assertEqual(lookup.call_count, 2)
            self.assertEqual(delivery.photo_response(key, authorized=True), (mime, raw))
            self.assertEqual(lookup.call_count, 3)
        self.assertTrue(native_sizes)
        # Observe decoder dimensions, rather than only asserting draft() was called.
        self.assertTrue(all(w <= 1600 and h <= 1200 for w, h in native_sizes), native_sizes)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), key)

    def test_orientation_no_upscale_and_private_metadata_removed(self):
        with Image.new("RGB", (120, 80), "red") as fixture:
            fixture.paste("blue", (60, 0, 120, 80))
            exif = Image.Exif()
            exif[274] = 6
            exif[315] = "PRIVATE_FIXTURE_OWNER"
            original = encoded(fixture, "image/jpeg", quality=95, exif=exif)
        key = hashlib.sha256(original[1]).hexdigest()
        with patch.object(store, "get_image", return_value=original):
            mime, raw = delivery.photo_response(key, "w=480", authorized=True)
        self.assertEqual(mime, "image/webp")
        self.assertNotIn(b"PRIVATE_FIXTURE_OWNER", raw)
        with Image.open(BytesIO(raw)) as result:
            self.assertEqual(result.size, (80, 120))
            self.assertEqual(dict(result.getexif()), {})
            self.assertNotIn("exif", result.info)
            red, blue = result.getpixel((40, 20)), result.getpixel((40, 100))
            self.assertGreater(red[0], red[2] + 150)
            self.assertGreater(blue[2], blue[0] + 150)

    def test_transparency_and_extreme_aspect_are_preserved(self):
        with Image.new("RGBA", (240, 120), (10, 100, 200, 0)) as fixture:
            fixture.paste((50, 180, 90, 128), (60, 20, 180, 100))
            original = encoded(fixture)
        with patch.object(store, "get_image", return_value=original):
            _, raw = delivery.photo_response("a" * 64, "w=480", authorized=True)
        with Image.open(BytesIO(raw)) as result:
            self.assertEqual(result.size, (240, 120))
            self.assertEqual(result.convert("RGBA").getpixel((0, 0))[3], 0)
            self.assertEqual(result.convert("RGBA").getpixel((100, 60))[3], 128)
        with Image.new("RGB", (100, 8000), "blue") as fixture:
            original = encoded(fixture)
        with patch.object(store, "get_image", return_value=original):
            _, raw = delivery.photo_response("b" * 64, "w=480", authorized=True)
        with Image.open(BytesIO(raw)) as result:
            self.assertLessEqual(result.height, delivery.MAX_HEIGHT)
            self.assertLessEqual(abs(result.width * 80 - result.height), 80)

    def test_embedded_color_profile_converted_before_metadata_strip_or_original_fallback(self):
        with Image.new("RGB", (100, 60), (45, 122, 200)) as fixture:
            profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            original = encoded(fixture, icc_profile=profile)
        with patch.object(store, "get_image", return_value=original), \
             patch.object(ImageCms, "profileToProfile", wraps=ImageCms.profileToProfile) as transform:
            mime, raw = delivery.photo_response("c" * 64, "w=480", authorized=True)
            transform.assert_called_once()
        self.assertEqual(mime, "image/webp")
        with Image.open(BytesIO(raw)) as result:
            self.assertNotIn("icc_profile", result.info)
            self.assertTrue(all(abs(a - b) <= 5 for a, b in zip(result.getpixel((20, 20)), (45, 122, 200))))
        delivery._CACHE.clear()
        with patch.object(store, "get_image", return_value=original), \
             patch.object(ImageCms, "profileToProfile", side_effect=ImageCms.PyCMSError("synthetic unsupported profile")):
            self.assertEqual(delivery.photo_response("c" * 64, "w=480", authorized=True), original)
        self.assertEqual(delivery._CACHE.bytes, 0)

    def test_real_logo_lossless_pixels_and_meaningful_size_reduction(self):
        source = delivery.LOGO_FILE.read_bytes()
        source_hash = hashlib.sha256(source).hexdigest()
        for width in (260, 520, 1040):
            with self.subTest(width=width):
                mime, raw = delivery.logo_response("w=" + str(width))
                self.assertEqual(mime, "image/webp")
                self.assertLess(len(raw), len(source) * .2)
                with Image.open(BytesIO(source)) as expected, Image.open(BytesIO(raw)) as actual:
                    ImageOps.exif_transpose(expected, in_place=True)
                    expected.thumbnail((width, delivery.MAX_HEIGHT), Image.Resampling.LANCZOS, reducing_gap=3.0)
                    self.assertEqual(actual.size, expected.size)
                    self.assertIsNone(ImageChops.difference(actual.convert("RGBA"), expected.convert("RGBA")).getbbox(alpha_only=False))
        self.assertEqual(hashlib.sha256(delivery.LOGO_FILE.read_bytes()).hexdigest(), source_hash)

    def test_queries_are_finite_and_errors_do_not_load_sources(self):
        bad = ("w=0", "w=-480", "w=481", "w=999999", "w=0480", "w=480&w=960",
               "w=480&x=1", "W=480", "w=480.0", "w=4e2", "%77=480", "w=%34%38%30", "x=480", "w=", "w=480;h=1")
        with patch.object(store, "get_image") as lookup:
            for query in bad:
                with self.subTest(query=query), self.assertRaises(ValueError):
                    delivery.photo_response("d" * 64, query, authorized=True)
            lookup.assert_not_called()
            self.assertIsNone(delivery.photo_response("d" * 64, "w=480"))
            lookup.assert_not_called()
        for query in ("w=480", "w=520&w=520", "w=260&raw=1"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                delivery.logo_response(query)

    def test_conversion_failure_returns_exact_original_without_caching_it(self):
        original = ("image/png", b"synthetic legacy source bytes")
        with patch.object(store, "get_image", return_value=original), \
             patch.object(delivery, "_webp", side_effect=OSError("synthetic encoder unavailable")):
            self.assertEqual(delivery.photo_response("e" * 64, "w=480", authorized=True), original)
        self.assertEqual(delivery._CACHE.bytes, 0)
        with patch.object(store, "get_image", return_value=None):
            self.assertIsNone(delivery.photo_response("f" * 64, "w=480", authorized=True))

    def test_cache_size_expiry_and_concurrent_conversion_are_bounded(self):
        cache = delivery.DerivativeCache(max_bytes=12, max_entries=2, max_entry_bytes=8, ttl=10)
        with patch.object(delivery.time, "monotonic", return_value=100):
            for key in range(20):
                cache.put(key, ("image/webp", b"123456"))
                self.assertLessEqual(cache.bytes, 12)
                self.assertLessEqual(len(cache.entries), 2)
            cache.put("large", ("image/webp", b"1" * 9))
            self.assertIsNone(cache.get("large"))
        with patch.object(delivery.time, "monotonic", return_value=111):
            self.assertIsNone(cache.get(19))
        active = 0
        peak = 0
        lock = threading.Lock()
        def loader():
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            return ("image/png", b"not retained")
        def conversion(*args, **kwargs):
            nonlocal active
            time.sleep(.01)
            with lock:
                active -= 1
            return ("image/webp", b"synthetic small preview")
        with patch.object(delivery, "_webp", side_effect=conversion):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda value: delivery._preview(("fixture", value), loader, 480), range(8)))
        self.assertEqual(peak, 1)
        self.assertTrue(all(value[0] == "image/webp" for value in results))


class ImageHttpPrivacyTests(unittest.TestCase):
    def setUp(self):
        from auto_parts_server import Handler, ThreadingHTTPServer
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        delivery._CACHE.clear()
        self.addCleanup(delivery._CACHE.clear)
        self.owner = False
        self.stack.enter_context(patch.object(api, "admin", side_effect=lambda h: self.owner))
        self.stack.enter_context(patch.dict(os.environ, {
            "AUTO_PARTS_WEBSITE_PUBLIC": "1", "AUTO_PARTS_PUBLIC_ORIGIN": "https://autovalta.example.lt",
            "AUTO_PARTS_SESSION_SECRET": "synthetic-image-http-fixture-" * 3}))
        self.settings = {"name": "AUTOVALTA", "phone": "+37061234567", "email": "",
                         "operator_name": "Testinis vykdytojas", "territory": "Testinė teritorija",
                         "services": {"buy": True, "parts": True, "transport": False}}
        self.stack.enter_context(patch.object(website.settings, "read", side_effect=lambda: self.settings))
        self.stack.enter_context(patch.object(website, "_database_ready"))
        with Image.new("RGB", (960, 720), "blue") as fixture:
            self.original = encoded(fixture)
        self.key = hashlib.sha256(self.original[1]).hexdigest()
        self.path = "/api/image/" + self.key
        self.rows = [{"status": "available", "photo": self.path, "photos": [self.path]}]
        self.stack.enter_context(patch.object(api, "image_references", side_effect=lambda path: self.rows))
        self.lookup = self.stack.enter_context(patch.object(store, "get_image", side_effect=lambda key: self.original if key == self.key else None))
        self.stack.enter_context(patch.object(store, "image_exists", side_effect=lambda key: key == self.key))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            client.request("GET", path)
            response = client.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            client.close()

    def test_cached_image_is_reauthorized_before_cache_or_source_access(self):
        status, preview, headers = self.get(self.path + "?w=480")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/webp")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotEqual(preview, self.original[1])
        self.lookup.reset_mock()
        self.rows[0]["website_visible"] = False
        with patch.object(delivery._CACHE, "get", wraps=delivery._CACHE.get) as cached:
            self.assertEqual(self.get(self.path + "?w=480")[0], 404)
            cached.assert_not_called()
            self.lookup.assert_not_called()
        self.rows[0].pop("website_visible")
        for mode, parts, state in (("0", True, "available"), ("1", False, "available"), ("1", True, "pending")):
            self.settings["services"]["parts"] = parts
            self.rows[0]["status"] = state
            with patch.dict(os.environ, {"AUTO_PARTS_WEBSITE_PUBLIC": mode}), \
                 patch.object(delivery._CACHE, "get", wraps=delivery._CACHE.get) as cached:
                self.assertEqual(self.get(self.path + "?w=480")[0], 404)
                cached.assert_not_called()
                self.lookup.assert_not_called()
        self.settings["services"]["parts"] = True
        self.rows[0].update(status="sold", sold_at=(datetime.now(timezone.utc) - timedelta(days=90)).isoformat())
        self.assertEqual(self.get(self.path + "?w=480")[0], 404)
        self.owner = True
        self.assertEqual(self.get(self.path + "?w=480")[0], 200)
        self.lookup.assert_not_called()

    def test_public_full_and_preview_strip_metadata_and_admin_keeps_original(self):
        with Image.new("RGB", (1920, 1440), "blue") as fixture:
            exif = Image.Exif()
            exif[315] = "SYNTHETIC_PRIVATE_METADATA"
            self.original = encoded(fixture, "image/jpeg", exif=exif)
        self.assertIn(b"SYNTHETIC_PRIVATE_METADATA", self.original[1])
        for query, width in (("", delivery.PUBLIC_FULL_WIDTH), ("?w=480", 480), ("?w=960", 960)):
            with self.subTest(query=query):
                status, raw, headers = self.get(self.path + query)
                self.assertEqual((status, headers["Content-Type"]), (200, "image/webp"))
                self.assertNotIn(b"SYNTHETIC_PRIVATE_METADATA", raw)
                with Image.open(BytesIO(raw)) as preview:
                    self.assertEqual(preview.size, (width, width * 3 // 4))
                    self.assertEqual(dict(preview.getexif()), {})
        self.owner = True
        self.assertEqual(self.get(self.path)[1], self.original[1])

    def test_public_never_falls_back_to_private_original_on_conversion_failure(self):
        with patch.object(delivery, "_webp", side_effect=OSError("Synthetic encoder failure")):
            self.owner = True
            self.assertEqual(self.get(self.path + "?w=480")[1], self.original[1])
            self.owner = False
            for query in ("", "?w=480", "?w=960"):
                status, raw, headers = self.get(self.path + query)
                self.assertEqual(status, 404)
                self.assertNotEqual(raw, self.original[1])
                self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(delivery._CACHE.bytes, 0)
        self.assertEqual(self.get(self.path)[0], 200)

    def test_original_routes_are_private_and_invalid_queries_fail_without_storage_read(self):
        status, raw, headers = self.get(self.path)
        self.assertEqual((status, headers["Content-Type"]), (200, "image/webp"))
        self.assertNotEqual(raw, self.original[1])
        self.owner = True
        status, raw, headers = self.get(self.path)
        self.assertEqual((status, raw, headers["Content-Type"]), (200, self.original[1], self.original[0]))
        self.lookup.reset_mock()
        for query in ("w=1", "w=480&w=960", "w=480&format=jpg"):
            self.assertEqual(self.get(self.path + "?" + query)[0], 400)
        self.lookup.assert_not_called()
        logo_source = delivery.LOGO_FILE.read_bytes()
        status, raw, headers = self.get("/autovalta-logo.png")
        self.assertEqual((status, raw, headers["Content-Type"]), (200, logo_source, "image/png"))
        status, raw, headers = self.get("/autovalta-logo.webp?w=260")
        self.assertEqual((status, headers["Content-Type"]), (200, "image/webp"))
        self.assertLess(len(raw), len(logo_source) / 20)
        self.assertEqual(self.get("/autovalta-logo.webp?w=261")[0], 400)


if __name__ == "__main__":
    unittest.main()
