"""Bounded runtime image previews; source files and stored originals are unchanged.

HTTP callers must determine current image access on EVERY request before calling
photo_response(..., authorized=True). Cached previews never grant authorization.
Only small derivatives are cached; decoding shares the existing upload semaphore.
"""
from collections import OrderedDict
from io import BytesIO
import math
from pathlib import Path
import re
from threading import Lock
import time

from PIL import Image, ImageOps

import auto_parts_storage as store

PHOTO_WIDTHS = frozenset((480, 960))
PUBLIC_FULL_WIDTH = 1600
LOGO_WIDTHS = frozenset((260, 520, 1040))
MAX_HEIGHT = 4096
CACHE_MAX_BYTES = 8 * 1024 * 1024
CACHE_MAX_ENTRIES = 64
CACHE_MAX_ENTRY_BYTES = 1024 * 1024
CACHE_TTL_SECONDS = 600
LOGO_FILE = Path(__file__).with_name("autovalta-logo.png")
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


class DerivativeCache:
    def __init__(self, max_bytes=CACHE_MAX_BYTES, max_entries=CACHE_MAX_ENTRIES,
                 max_entry_bytes=CACHE_MAX_ENTRY_BYTES, ttl=CACHE_TTL_SECONDS):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.max_entry_bytes = min(max_entry_bytes, max_bytes)
        self.ttl = ttl
        self.entries = OrderedDict()
        self.bytes = 0
        self.lock = Lock()

    def _remove(self, key):
        value, _ = self.entries.pop(key)
        self.bytes -= len(value[1])

    def get(self, key):
        with self.lock:
            item = self.entries.get(key)
            if item is None:
                return None
            value, expires = item
            if expires <= time.monotonic():
                self._remove(key)
                return None
            self.entries.move_to_end(key)
            return value

    def put(self, key, value):
        if value[0] != "image/webp" or not 0 < len(value[1]) <= self.max_entry_bytes:
            return
        with self.lock:
            if key in self.entries:
                self._remove(key)
            now = time.monotonic()
            for old, (_, expires) in tuple(self.entries.items()):
                if expires <= now:
                    self._remove(old)
            while self.entries and (self.bytes + len(value[1]) > self.max_bytes
                                    or len(self.entries) >= self.max_entries):
                self._remove(next(iter(self.entries)))
            self.entries[key] = (value, now + self.ttl)
            self.bytes += len(value[1])

    def clear(self):
        with self.lock:
            self.entries.clear()
            self.bytes = 0

    def discard_photos(self, image_ids):
        with self.lock:
            for key in tuple(self.entries):
                if isinstance(key, tuple) and len(key) >= 2 and key[0] == "photo" and key[1] in image_ids:
                    self._remove(key)


_CACHE = DerivativeCache()


def invalidate_photos(image_ids):
    """Forget local derivatives only after the erasure transaction commits."""
    _CACHE.discard_photos(frozenset(image_ids))


def requested_width(query, widths, default=None):
    # A finite, canonical query vocabulary prevents arbitrary resize work/cache
    # growth. Reject repeated/unknown/encoded fields rather than guessing intent.
    if query == "":
        return default
    if not isinstance(query, str) or not re.fullmatch(r"w=[0-9]{3,4}", query):
        raise ValueError("Invalid image width")
    width = int(query[2:])
    if width not in widths or query != "w=" + str(width):
        raise ValueError("Unsupported image width")
    return width


def _webp(raw, mime, width, *, lossless=False):
    """Called with the shared decoder semaphore held, never while handling auth."""
    if mime not in _FORMATS or not isinstance(raw, bytes) or not 0 < len(raw) <= store.MAX_IMAGE:
        raise ValueError("Unsupported image")
    with Image.open(BytesIO(raw), formats=[_FORMATS[mime]]) as source:
        if source.width * source.height > store.MAX_PIXELS or getattr(source, "is_animated", False):
            raise ValueError("Unsupported image dimensions")
        # JPEG draft reduces peak memory before EXIF orientation and resizing.
        # Rotated images need the original-axis box passed to the JPEG decoder.
        orientation = source.getexif().get(274, 1)
        rotated = orientation in (5, 6, 7, 8)
        oriented_width, oriented_height = source.size[::-1] if rotated else source.size
        scale = min(1, width / oriented_width, MAX_HEIGHT / oriented_height)
        target_box = (max(1, math.ceil(oriented_width * scale)),
                      max(1, math.ceil(oriented_height * scale)))
        draft_box = target_box[::-1] if rotated else target_box
        if source.format == "JPEG":
            source.draft("RGB", draft_box)
        ImageOps.exif_transpose(source, in_place=True)
        source.thumbnail((width, MAX_HEIGHT), Image.Resampling.LANCZOS, reducing_gap=3.0)
        alpha = "A" in source.getbands() or "transparency" in source.info
        profile = source.info.get("icc_profile")
        if profile:
            # Honor display color first, then strip ancillary metadata. Simply
            # dropping AdobeRGB/P3 profiles changes how product colors appear.
            if not isinstance(profile, bytes) or len(profile) > 1024 * 1024:
                raise ValueError("Unsupported color profile")
            try:
                from PIL import ImageCms
                source_profile = ImageCms.ImageCmsProfile(BytesIO(profile))
                normalized = source.convert("RGBA" if alpha else "RGB") if source.mode in ("1", "P") else source
                try:
                    prepared = ImageCms.profileToProfile(normalized, source_profile,
                        ImageCms.createProfile("sRGB"), outputMode="RGBA" if alpha else "RGB")
                finally:
                    if normalized is not source:
                        normalized.close()
            except Exception as exc:
                # The caller returns the untouched source when a profile cannot
                # be interpreted; never silently guess a different color space.
                raise ValueError("Color profile conversion unavailable") from exc
        else:
            prepared = source.convert("RGBA" if alpha else "RGB")
        with prepared:
            # Do not copy GPS, camera/owner EXIF, XMP, comments or ancillary data.
            prepared.info.clear()
            output = BytesIO()
            prepared.save(output, "WEBP", lossless=lossless,
                          quality=80 if lossless else 84, method=4,
                          exact=True, exif=b"", xmp=b"", icc_profile=b"")
            return "image/webp", output.getvalue()


def _preview(cache_key, loader, width, *, lossless=False, allow_original_fallback=True):
    hit = _CACHE.get(cache_key)
    if hit is not None:
        return hit
    # Load original bytes only after entering the single decoder slot. Multiple
    # cold requests cannot each retain an 8 MB source while waiting to decode.
    with store._IMAGE_DECODER:
        hit = _CACHE.get(cache_key)
        if hit is not None:
            return hit
        original = loader()
        if original is None:
            return None
        try:
            result = _webp(original[1], original[0], width, lossless=lossless)
        except (OSError, ValueError, TypeError, SyntaxError, KeyError, MemoryError,
                Image.DecompressionBombError):
            # Only private/admin or the static logo may fall back to source.
            # Public inventory must never expose unstripped EXIF, GPS or XMP,
            # even if a legacy image or encoder fails. Never cache originals.
            return original if allow_original_fallback else None
        _CACHE.put(cache_key, result)
        return result


def photo_response(image_id, query="", *, authorized=False, public=False):
    if authorized is not True:
        return None
    if not isinstance(image_id, str) or not re.fullmatch(r"[0-9a-f]{64}", image_id):
        raise ValueError("Invalid image identifier")
    width = requested_width(query, PHOTO_WIDTHS)
    if width is None:
        if not public:
            return store.get_image(image_id)
        # A public full-size viewer gets a larger, metadata-free derivative;
        # the administrator still has the byte-exact stored original.
        width = PUBLIC_FULL_WIDTH
    # Other application processes may have erased this source after caching
    # their own preview. Authorization and source existence precede every hit.
    # A response already in flight at erasure time may finish naturally.
    if not store.image_exists(image_id):
        invalidate_photos([image_id])
        return None
    return _preview(("photo", image_id, width), lambda: store.get_image(image_id), width,
                    allow_original_fallback=not public)


def logo_response(query=""):
    width = requested_width(query, LOGO_WIDTHS, default=520)
    version = LOGO_FILE.stat()
    key = ("logo", version.st_mtime_ns, version.st_size, width)
    return _preview(key, lambda: ("image/png", LOGO_FILE.read_bytes()), width, lossless=True)
