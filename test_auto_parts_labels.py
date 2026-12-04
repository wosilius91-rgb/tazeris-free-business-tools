import unittest
from unittest.mock import patch
from io import BytesIO
import base64
from PIL import Image
import zxingcpp
from auto_parts_labels import label_candidates, original_label_candidates, merge_candidates, photo_label_candidates

def fixture(value):
    barcode=zxingcpp.create_barcode(value,zxingcpp.BarcodeFormat.QRCode)
    image=Image.fromarray(barcode.to_image(scale=6))
    buffer=BytesIO()
    image.save(buffer,"JPEG",quality=95)
    return base64.b64encode(buffer.getvalue()).decode("ascii")

class LabelTests(unittest.TestCase):
    def test_real_decode_and_deduplication(self):
        image=fixture("OEM-1234567")
        self.assertEqual(label_candidates([image,image]),{"state":"found","codes":["OEM-1234567"]})
    def test_links_and_plain_words_not_codes(self):
        self.assertEqual(label_candidates([fixture("https://example.com/123"),fixture("HELLO")]),{"state":"not_found","codes":[]})
    def test_invalid_preview(self):
        self.assertEqual(label_candidates(["!!!"]),{"state":"failed","codes":[]})

    def test_small_label_in_large_original(self):
        barcode=zxingcpp.create_barcode("OEM-9876543",zxingcpp.BarcodeFormat.QRCode)
        label=Image.fromarray(barcode.to_image(scale=3)).convert("RGB")
        image=Image.new("RGB",(2048,1600),"white")
        image.paste(label,(1510,1100))
        buffer=BytesIO()
        image.save(buffer,"JPEG",quality=95)
        raw=buffer.getvalue()
        self.assertEqual(original_label_candidates(raw),{"state":"found","codes":["OEM-9876543"]})
        self.assertEqual(original_label_candidates(raw),{"state":"found","codes":["OEM-9876543"]})

    def test_second_pass_ignores_urls_and_corruption(self):
        self.assertEqual(original_label_candidates(base64.b64decode(fixture("https://example.com/123"))),{"state":"not_found","codes":[]})
        self.assertEqual(original_label_candidates(b"invalid"),{"state":"failed","codes":[]})

    def test_merge_candidates_keeps_unique_codes_and_bounds(self):
        results=[{"state":"found","codes":["OEM-1234","OEM-1234"]},{"state":"found","codes":[str(n) for n in range(1000,1020)]}]
        self.assertEqual(merge_candidates(results),{"state":"found","codes":["OEM-1234"]+[str(n) for n in range(1000,1011)]})

    def test_photo_combines_distinct_preview_and_original_codes(self):
        with patch("auto_parts_labels.label_candidates", return_value={"state":"found","codes":["SERIAL1234"]}), \
             patch("auto_parts_labels.original_label_candidates", return_value={"state":"found","codes":["SERIAL1234","OEM-9876543"]}) as scan:
            self.assertEqual(photo_label_candidates("preview",b"original"),
                             {"state":"found","codes":["SERIAL1234","OEM-9876543"]})
            scan.assert_called_once_with(b"original")

    def test_photo_retains_preview_when_original_scan_fails(self):
        with patch("auto_parts_labels.label_candidates", return_value={"state":"found","codes":["OEM-1234567"]}), \
             patch("auto_parts_labels.original_label_candidates", return_value={"state":"failed","codes":[]}):
            self.assertEqual(photo_label_candidates("preview",b"original"),
                             {"state":"found","codes":["OEM-1234567"]})

    def test_photo_skips_original_at_candidate_limit(self):
        found={"state":"found","codes":[str(n) for n in range(1000,1012)]}
        with patch("auto_parts_labels.label_candidates", return_value=found), \
             patch("auto_parts_labels.original_label_candidates") as scan:
            self.assertEqual(photo_label_candidates("preview",b"original"),found)
            scan.assert_not_called()
