import unittest
from io import BytesIO
import base64
from PIL import Image
import zxingcpp
from auto_parts_labels import label_candidates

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
