"""Bounded local barcode decoding, not visual product identification.
No external requests, no OEM inference, no logging of decoded values.
"""
import base64
import re
from io import BytesIO
from PIL import Image, ImageOps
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


def original_label_candidates(data):
    """Second pass for small labels lost in the compressed 768px preview.
    Bound decoding on the free server. Never store or transmit this derivative.
    Large non-JPEG originals retain the preview-only behavior.
    """
    import auto_parts_storage as store
    try:
        if len(data)>store.MAX_IMAGE:
            raise ValueError("Oversized photo")
        with store._IMAGE_DECODER, Image.open(BytesIO(data)) as original:
            if original.width*original.height>store.MAX_PIXELS or getattr(original,"is_animated",False):
                raise ValueError("Invalid photo")
            if original.format=="JPEG":
                original.draft("L",(2048,2048))
            if original.width*original.height>12_000_000:
                return {"state":"not_found","codes":[]}
            # Grayscale first, with a bounded scan image and no EXIF rewrite.
            image=ImageOps.exif_transpose(original.convert("L"))
            image.thumbnail((2048,2048),Image.Resampling.LANCZOS)
            codes=[]
            for barcode in zxingcpp.read_barcodes(image):
                code=barcode.text.strip()
                if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{3,79}",code)
                    and re.search(r"[0-9]",code) and code not in codes):
                    codes.append(code)
                    if len(codes)>=12: break
            return {"state":"found" if codes else "not_found","codes":codes}
    except Exception:
        return {"state":"failed","codes":[]}

def merge_candidates(results):
    codes=[]
    failed=False
    for result in results:
        failed=failed or result["state"]=="failed"
        for code in result["codes"]:
            if code not in codes:
                codes.append(code)
                if len(codes)>=12:
                    return {"state":"found","codes":codes}
    return {"state":"found" if codes else "failed" if failed else "not_found","codes":codes}


def photo_label_candidates(encoded, data):
    """Combine the preview and bounded original scans, never infer an OEM.

    Skip the second scan once the candidate limit is reached. For a small
    original the preview retains spatial resolution, but the original can
    still recover a barcode damaged by preview JPEG compression.
    """
    first = label_candidates([encoded])
    if len(first["codes"]) >= 12:
        return first
    return merge_candidates([first, original_label_candidates(data)])
