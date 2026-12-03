"""Bounded local barcode decoding, not visual product identification.
No external requests, no OEM inference, no logging of decoded values.
"""
import base64
import re
from io import BytesIO
from PIL import Image
import zxingcpp

def label_candidates(previews):
    codes=[]
    failed=False
    for preview in previews[:6]:
        try:
            if len(preview)>60000:
                raise ValueError("Oversized preview")
            with Image.open(BytesIO(base64.b64decode(preview,validate=True))) as image:
                if image.width*image.height>768*768 or image.format!="JPEG":
                    raise ValueError("Invalid preview")
                for barcode in zxingcpp.read_barcodes(image.convert("L")):
                    code=barcode.text.strip()
                    if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{3,79}",code)
                        and re.search(r"[0-9]",code) and code not in codes):
                        codes.append(code)
                        if len(codes)>=12:
                            return {"state":"found","codes":codes}
        except Exception:
            failed=True
    return {"state":"found" if codes else "failed" if failed else "not_found","codes":codes}
