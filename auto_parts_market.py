"""Conservative, read-only Lithuania-targeted offer comparison for private valuations.

Search snippets locate pages; they never supply an accepted price. ``verified``
means that the original product page was fetched and its own offer parsed. It
does not mean owner approval, tested condition, or a completed sale.
"""

from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
import time
import unicodedata
from threading import Lock
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree


MAX_SECONDS = 40
SEARCH_SECONDS = 25
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_PAGES = 8
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="autovalta-market")
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
_FX_LOCK = Lock()
_FX_CACHE = None
_AVAILABLE = {"instock", "limitedavailability", "onlineonly", "instoreonly"}
_CONDITIONS = {"usedcondition": "used", "newcondition": "new", "refurbishedcondition": "refurbished"}
_CONTROL_HEAD = r"\b(?:valdymo\s+pult\w*|control\s+(?:head|panel|console)\w*|colour\s+console|color\s+console|bedienteil\w*|bedieningspaneel\w*|bedieningsunit\w*|cabezal\s+(?:de\s+)?control)\b"
_ACCESSORIES = (
    r"\b(?:anten\w*|aerial\w*)\b",
    r"\b(?:mikrofon\w*|microphone\w*|microfoon\w*|handmicrofoon\w*|microfono\w*|spreeksleutel\w*)\b",
    r"\b(?:garsiakalb\w*|speaker\w*|luidspreker\w*|lautsprecher\w*|altavoz\w*)\b",
    r"\b(?:remel\w*|laikikl\w*|tvirtinim\w*|bracket\w*|mount\w*|holder\w*|frame\w*)\b",
    r"\b(?:adapter\w*|perejim\w*)\b",
    r"\b(?:kabel\w*|cable\w*|laid\w*)\b",
    r"\b(?:dangtel\w*|cover\w*|case\w*)\b",
    r"\b(?:apkab\w*|clamp\w*)\b",
    _CONTROL_HEAD,
)
_GENERIC_WORDS = frozenset("""
    naudotas naudota naudoti naudotos naujas nauja originalus originali original
    used new condition automobilis automobilio automobilinis automobiline
    automobiliu autodetale detale dalis parduodamas parduodama kaina kainos
    radijo radijas rysio stotele stotis radio transceiver terminal terminalas
    tetra cb am fm uhf vhf dab valdymo pultas control head panel console
    colour color display colourdisplay farbdisplay spalvotas spalvota spalvotu bedienteil bedieningspaneel bedieningsunit cabezal
    zarna zarnos hose vamzdis vamzdelis pipe tube ausinimo cooling radiator
    zibintas zibintai lempa lempute sviesa headlight taillight headlamp lamp light
    priekinis priekinio priekine galinis galinio galine kairys kairysis kaire
    desinys desinysis desine front rear left right virsutinis apatinis upper lower
    komplektas komplekte set kit juodas juoda black baltas balta white
    eur euro lietuva lietuvoje lt the for with and pagal preke item product
""".split())
_FAMILY_WORD = re.compile(r"^(?:radij|stotel|stoti|zarn|zibint|vamzd|au[sš]in|priekin|galin|kair|desin|naudot|nauj|original|automobil)\w*$")
_ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}
_SOLD_TEXT = re.compile(r"^(?:parduota|parduotas|preke\s+(?:isparduota|nebeturime)|skelbimas\s+(?:neaktyvus|pasibaiges)|sold\s*out|out\s*of\s*stock|sold|verkauft|nicht\s+verfugbar|vendido|vendu|verkocht)$")
_LOCAL_ENDED_STATUS = re.compile(r"^(?:(?:si|sita)\s+)?(?:preke\s+(?:isparduota|parduota|nepasiekiama|nebeturime|nebera\s+sandelyje)|(?:sis\s+)?skelbimas\s+(?:neaktyvus|pasibaiges|nebegalioja|pasalintas|istrintas)|skelbimo\s+galiojimas\s+pasibaiges|(?:prekes\s+)?nera\s+sandelyje)$")
_ENDED_TEXT = re.compile(r"(?:this listing (?:was |has )?ended|item is no longer available|listing has ended|angebot (?:wurde beendet|beendet)|este anuncio (?:ha finalizado|ya no esta disponible))", re.I)
_DAMAGED_GLOBAL = re.compile(r"\b(?:defekt\w*|beschadigt\w*|beschadigd\w*|gebrochen\w*|afgeknipt|averiad\w*|defectuos\w*|endommag\w*|guasto|guasta|rotto|rotta|en\s+panne|para\s+piezas|pour\s+pieces|nicht\s+funktionsfahig)\b")
_RECOGNITION_DAMAGE = re.compile(r"\b(?:itruk\w*|suluz\w*|suged\w*|neveik\w*|defekt\w*|dauzt\w*|remontuotin\w*|pazeist\w*|surudij\w*|korozij\w*|nesandaru\w*|broken|damaged|cracked|faulty|not\s+working|for\s+spares|spares\s+or\s+repair)\b")


def _norm(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value).casefold()) if not unicodedata.combining(c))


def _term(value):
    if isinstance(value, dict):
        value = value.get("@id", "")
    return re.split(r"[/#]", str(value).rstrip("/"))[-1].casefold()


def _unsuitable(value):
    from auto_parts_server import unsuitable_comparison
    return unsuitable_comparison(value) or bool(_DAMAGED_GLOBAL.search(_norm(value)))


def _without_explicit_no_defects(value):
    """Ignore only a complete affirmative Lithuanian 'no defects' clause.

    A real seller may describe a working item as "be defektų". Do not
    interpret this as damage, but retain all other damage words, questions,
    double negatives and qualified/uncertain descriptions.
    """
    return re.sub(r"(^|[,.;:!]\s*)be\s+(?:matomu\s+)?defektu(?=\s*(?:[,.;:!]|$))",
                  r"\1", _norm(value))


def _seller_description_conflicts(value):
    """Seller notes must not contradict active, usable offer evidence."""
    cleaned = _without_explicit_no_defects(value)
    status = " ".join(cleaned.split()).rstrip(" .!…:")
    return bool(_unsuitable(cleaned) or _RECOGNITION_DAMAGE.search(status)
                or _SOLD_TEXT.fullmatch(status) or _LOCAL_ENDED_STATUS.fullmatch(status)
                or _ENDED_TEXT.search(status)
                or re.search(r"\b(?:skelbimas\s+(?:nebegalioja|neaktyvus|pasibaiges|pasalintas|istrintas)|preke\s+(?:jau\s+)?(?:parduota|isparduota|nepasiekiama)|item\s+(?:has\s+been|is)\s+sold)\b", status))


def _url(value):
    """Global public DNS names; resolution is separately checked and pinned."""
    from auto_parts_domain import safe_source_url
    return safe_source_url(value)


def lithuanian_offer_url(url):
    """Conservative market scope: Lithuanian-targeted public .lt URLs.

    A country-code domain is not proof of the seller's physical location.
    International sites and non-EUR offers are excluded from local estimates.
    """
    try:
        host = urlsplit(_url(url)).hostname or ""
        return host.endswith(".lt")
    except (ValueError, TypeError, AttributeError):
        return False


def _key(url):
    from auto_parts_domain import comparable_listing_key
    return comparable_listing_key(url)


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Preserve TLS hostname validation while connecting to an inspected IP."""
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def _public_address(host):
    addresses = {entry[4][0] for entry in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(address).is_global or ipaddress.ip_address(address).is_multicast for address in addresses):
        raise ValueError("Non-public market address")
    return sorted(addresses, key=lambda a: (":" in a, a))[0]


def _fetch_page(url, deadline, *, mime_types=("text/html", "application/xhtml+xml"), max_bytes=MAX_PAGE_BYTES, redirects=True, permission=None):
    """Fetch one small public HTML page, validating every redirect and DNS answer."""
    current = _url(url)
    # A Lithuanian offer lookup must stay in the declared market scope.
    # Do not contact a foreign redirect target merely to reject its price later.
    local_only = lithuanian_offer_url(current)
    visited = set()
    for _ in range(3):
        if current in visited:
            return None
        visited.add(current)
        if time.monotonic() >= deadline:
            return None
        # Each redirect is a new external request, not part of the already
        # dispatched request. Fence it before DNS and again after DNS.
        if permission is not None:
            permission()
        if time.monotonic() >= deadline:
            return None
        p = urlsplit(current)
        address = _public_address(p.hostname)
        if permission is not None:
            permission()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        connection = _PinnedHTTPS(p.hostname, address, min(4, remaining))
        response = None
        try:
            target = urlunsplit(("", "", p.path, p.query, ""))
            connection.request("GET", target, headers={
                "User-Agent": "AUTOVALTA/1.0 (private product price comparison)",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "lt,en;q=0.5",
                "Accept-Encoding": "identity",
                # Ask caches to revalidate rather than serve an old active offer.
                "Cache-Control": "no-cache",
            })
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                if not redirects:
                    return None
                location = response.getheader("Location", "")
                # Missing or ambiguous Location is not an instruction to fetch
                # again. http.client joins repeated headers with commas; reject
                # those conservatively, as well as malformed raw URI references.
                if (not isinstance(location, str) or not 1 <= len(location) <= 2048
                        or re.search(r"[\s\\,\x00-\x1f\x7f]", location)):
                    return None
                current = _url(urljoin(current, location))
                if local_only and not lithuanian_offer_url(current):
                    return None
                continue
            if response.status != 200:  # Includes challenges, throttling and login walls.
                return None
            # Explicitly stale or failed-revalidation responses cannot prove an
            # offer is still active, even if the cached HTML says InStock.
            warning = response.getheader("Warning", "")
            if re.search(r"(?:^|,)\s*(?:110|111)\s", warning):
                return None
            content_type = response.getheader("Content-Type", "").lower()
            # http.client joins repeated fields with commas. Content-Type is
            # a singleton field; parsing only the prefix may accept a conflicting
            # second MIME type after the first charset parameter.
            if "," in content_type:
                return None
            if content_type.split(";")[0].strip() not in mime_types:
                return None
            if response.getheader("Content-Encoding", "identity").lower() not in ("", "identity"):
                return None
            length = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            # Ambiguous framing must not become verified price evidence.
            if transfer is not None and (transfer.strip().lower() != "chunked" or length is not None):
                return None
            # A close-delimited body cannot distinguish a clean EOF from a
            # dropped connection. It is not sufficient for verified pricing.
            if length is None and transfer is None:
                return None
            expected = None
            if length is not None:
                if not re.fullmatch(r"[0-9]{1,12}", length):
                    return None
                expected = int(length)
                if expected > max_bytes:
                    return None
            chunks, size = [], 0
            while size <= max_bytes:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                # HTTPConnection may detach its socket when Connection: close
                # is advertised; the response still owns the live stream.
                sock = connection.sock or getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
                if sock is not None:
                    sock.settimeout(min(3, remaining))
                # read1 returns after a bounded underlying read; read(size)
                # can wait for many small chunks and exceed the wall deadline.
                try:
                    chunk = response.read1(min(65536, max_bytes + 1 - size))
                except (OSError, http.client.HTTPException):
                    return None
                if time.monotonic() > deadline:
                    return None
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            # A syntactically valid prefix may contain a price but omit a
            # later sold-out marker. Never parse an incomplete declared body.
            if size > max_bytes or (expected is not None and size != expected):
                return None
            charset = re.search(r"charset=[\"']?([a-z0-9._-]+)", content_type)
            try:
                html = b"".join(chunks).decode(charset.group(1) if charset else "utf-8", errors="strict")
            except (LookupError, UnicodeError):
                return None
            return current, html
        finally:
            # With Connection: close, http.client detaches the response stream
            # from the connection. Close the response explicitly even when a
            # redirect or invalid headers make us return before reading its body.
            try:
                if response is not None:
                    response.close()
            finally:
                connection.close()
    return None


def parse_ecb_rates(raw, *, now=None):
    """ECB rates are foreign units per EUR, not EUR per foreign unit."""
    if not isinstance(raw, str) or len(raw) > 64000 or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
        raise ValueError("Invalid ECB response")
    root = ElementTree.fromstring(raw)
    namespace = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}"
    dated = [node for node in root.iter(namespace + "Cube") if "time" in node.attrib]
    if len(dated) != 1:
        raise ValueError("Missing ECB rate date")
    point = datetime.strptime(dated[0].attrib["time"], "%Y-%m-%d").date()
    today = (now or datetime.now(timezone.utc)).date()
    if not 0 <= (today - point).days <= 7:
        raise ValueError("Stale or future ECB rates")
    rates = {"EUR": Decimal(1)}
    for node in dated[0]:
        currency, rate = node.get("currency", ""), node.get("rate", "")
        if node.tag != namespace + "Cube" or not re.fullmatch(r"[A-Z]{3}", currency) or currency in rates:
            raise ValueError("Invalid ECB currency")
        value = Decimal(rate)
        if not value.is_finite() or not 0 < value <= 1000000:
            raise ValueError("Invalid ECB rate")
        rates[currency] = value
    if len(rates) < 2:
        raise ValueError("Empty ECB rates")
    return {"date": point.isoformat(), "rates": rates}


def _exchange_rates(deadline):
    global _FX_CACHE
    remaining = max(0, deadline - time.monotonic())
    if not _FX_LOCK.acquire(timeout=remaining):
        raise TimeoutError("ECB rate lookup busy")
    try:
        today = datetime.now(timezone.utc).date()
        if (_FX_CACHE is not None and time.monotonic() - _FX_CACHE[0] < 21600
                and 0 <= (today - datetime.fromisoformat(_FX_CACHE[1]["date"]).date()).days <= 7):
            return _FX_CACHE[1]
        page = _fetch_page(ECB_URL, min(deadline, time.monotonic() + 5),
                           mime_types=("application/xml", "text/xml"), max_bytes=64000, redirects=False)
        if page is None or page[0] != ECB_URL:
            raise ValueError("ECB unavailable")
        rates = parse_ecb_rates(page[1])
        _FX_CACHE = (time.monotonic(), rates)
        return rates
    finally:
        _FX_LOCK.release()


def _eur_source(source, deadline):
    value = dict(source, original_price=source["price"], original_currency=source["currency"])
    if source["currency"] == "EUR":
        return value
    value.update(price=None, currency="EUR")
    try:
        rates = _exchange_rates(deadline)
        rate = rates["rates"][source["currency"]]
        amount = Decimal(str(source["price"])) / rate
        cents = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if not 0 < cents <= 100000000:
            raise ValueError("Invalid converted offer")
        value.update(price=cents / 100, exchange_rate=str(rate), exchange_rate_date=rates["date"],
                     exchange_rate_source=ECB_URL, exchange_rate_basis="foreign_units_per_eur")
    except (ValueError, KeyError, InvalidOperation, OSError, TimeoutError, ElementTree.ParseError):
        value["conversion_unavailable"] = True
    return value


def validated_offer_evidence(source):
    """Normalize server-observed original-page evidence for a stored proposal.

    This is not a public submission contract. Browser/model output never supplies
    source records: only the server's original-page market lookup may do so.
    """
    try:
        if (not isinstance(source, dict) or source.get("verified") is not True
                or source.get("active") is not True or source.get("identity_match") != "exact"
                or source.get("source") != "product_page" or source.get("evidence") not in ("jsonld_offer", "product_meta")
                or source.get("currency") != "EUR" or source.get("condition") not in ("used", "new", "refurbished")):
            return None
        cents = _cents(source.get("price"))
        if cents is None:
            return None
        observed = datetime.fromisoformat(source.get("observed_at", "").replace("Z", "+00:00"))
        if observed.tzinfo is None:
            return None
        entry = {"url": _url(source.get("url")), "title": str(source.get("title", ""))[:300],
                 "price": cents / 100, "currency": "EUR", "condition": source["condition"],
                 "source": "product_page", "evidence": source["evidence"], "verified": True,
                 "active": True, "identity_match": "exact", "observed_at": observed.isoformat()}
        original_currency = source.get("original_currency", "EUR")
        original_cents = _cents(source.get("original_price", source["price"]), max_amount=1000000000000)
        if not isinstance(original_currency, str) or not re.fullmatch(r"[A-Z]{3}", original_currency) or original_cents is None:
            return None
        entry.update(original_price=original_cents / 100, original_currency=original_currency)
        if original_currency != "EUR":
            if source.get("exchange_rate_source") != ECB_URL or source.get("exchange_rate_basis") != "foreign_units_per_eur":
                return None
            rate = Decimal(str(source.get("exchange_rate", "")))
            date = datetime.strptime(source.get("exchange_rate_date", ""), "%Y-%m-%d").date()
            if not rate.is_finite() or not 0 < rate <= 1000000 or not 0 <= (observed.date() - date).days <= 7:
                return None
            expected = int((Decimal(original_cents) / rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if expected != cents:
                return None
            entry.update(exchange_rate=str(rate), exchange_rate_date=date.isoformat(),
                         exchange_rate_source=ECB_URL, exchange_rate_basis="foreign_units_per_eur")
        elif original_cents != cents:
            return None
        return entry
    except (ValueError, TypeError, KeyError, InvalidOperation, AttributeError):
        return None


def validated_local_offer_evidence(source):
    """Only original EUR offers on Lithuanian-targeted sites may price a draft."""
    entry = validated_offer_evidence(source)
    if entry is None or not lithuanian_offer_url(entry["url"]) or entry["original_currency"] != "EUR":
        return None
    return entry


class _DuplicateStructuredKey(ValueError):
    """JSON with repeated keys does not identify a unique offer."""


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateStructuredKey("Repeated structured data key")
        result[key] = value
    return result


class _Page(HTMLParser):
    # Join status text across inline markup, but not unrelated block elements.
    _STATUS_BREAKS = frozenset("address article aside blockquote br button dd div dl dt fieldset footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p section table td th tr ul script style noscript".split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.canonicals = []
        self.json = []
        self.h1 = []
        self.title = []
        self.sold = False
        self.ambiguous_json = False
        self._script = None
        self._h1 = False
        self._title = False
        self._skip = 0
        self._status_text = ""

    def handle_starttag(self, tag, attrs):
        # Browsers keep the first duplicate attribute, while dict(attrs)
        # keeps the last. Conflicting attributes must not turn a sold or
        # differently priced listing into verified evidence.
        if tag in ("meta", "link", "script"):
            seen = {}
            evidence_keys = {"meta": {"property", "name", "content"},
                             "link": {"rel", "href"},
                             "script": {"type"}}[tag]
            for key, value in attrs:
                if key in evidence_keys and key in seen and seen[key] != value:
                    self.ambiguous_json = True
                seen[key] = value
        a = dict(attrs)
        if tag in self._STATUS_BREAKS:
            self._status_text = ""
        if tag == "script":
            self._skip += 1
            if (a.get("type") or "").lower().split(";")[0].strip() == "application/ld+json":
                self._script = []
        elif tag in ("style", "noscript"):
            self._skip += 1
        elif tag == "h1":
            self._h1 = True
        elif tag == "title":
            self._title = True
        elif tag == "meta":
            key = a.get("property", a.get("name", "")).lower()
            if key and a.get("content") is not None:
                self.meta.setdefault(key, []).append(a["content"].strip())
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonicals.append(a.get("href"))

    def handle_endtag(self, tag):
        if tag in self._STATUS_BREAKS:
            self._status_text = ""
        if tag == "script":
            if self._script is not None:
                raw = "".join(self._script).strip()
                if len(raw) <= 512000:
                    try:
                        self.json.append(json.loads(raw, object_pairs_hook=_unique_json_object))
                    except _DuplicateStructuredKey:
                        self.ambiguous_json = True
                    except (ValueError, RecursionError):
                        self.ambiguous_json = True
                else:
                    self.ambiguous_json = True
                self._script = None
            self._skip = max(0, self._skip - 1)
        elif tag in ("style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag == "h1":
            self._h1 = False
        elif tag == "title":
            self._title = False

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
        if self._skip:
            return
        if self._h1:
            self.h1.append(data)
        if self._title:
            self.title.append(data)
        fragment = " ".join(_norm(data).split())
        if not fragment:
            return
        self._status_text = (self._status_text + " " + fragment).strip()[-512:]
        for status in (fragment, self._status_text):
            status = status.rstrip(" .!…:")
            if (_SOLD_TEXT.fullmatch(status) or _LOCAL_ENDED_STATUS.fullmatch(status)
                    or _ENDED_TEXT.search(status)):
                self.sold = True


def _nodes(value):
    """Visit top-level/graph/mainEntity products, never related-item carousels."""
    if isinstance(value, list):
        for item in value:
            yield from _nodes(item)
    elif isinstance(value, dict):
        yield value
        for field in ("@graph", "mainEntity"):
            if isinstance(value.get(field), (dict, list)):
                yield from _nodes(value[field])


def _types(node):
    value = node.get("@type", [])
    return {_term(v) for v in (value if isinstance(value, list) else [value])}


def _cents(value, *, max_amount=1000000):
    if isinstance(value, bool) or not isinstance(value, (str, float, int, Decimal)):
        return None
    raw = str(value).strip()
    # Interior whitespace is allowed only as a real thousands separator.
    # Otherwise "80 90" or "1 00" would silently become a fabricated price.
    if re.search(r"[ \u00a0\u202f]", raw):
        if not re.fullmatch(r"[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+(?:[,.][0-9]{1,2})?", raw):
            return None
        raw = re.sub(r"[ \u00a0\u202f]", "", raw)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", raw):
        raw = raw.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d{1,2}", raw):
        raw = raw.replace(",", "")
    elif re.fullmatch(r"\d+(?:[,.]\d{1,2})?", raw):
        raw = raw.replace(",", ".")
    else:
        return None
    try:
        amount = Decimal(raw)
        if not amount.is_finite() or not 0 < amount <= max_amount:
            return None
        return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return None


def _codes(identity):
    value = identity.get("visible_codes", [])
    return [v.strip() for v in value[:5] if isinstance(v, str) and 4 <= len(v.strip()) <= 40] if isinstance(value, list) else []


def _specific_words(query):
    words = re.findall(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", _norm(query))
    return [w for w in words if w not in _GENERIC_WORDS and not _FAMILY_WORD.fullmatch(w)
            and w not in _ROMAN and not re.fullmatch(r"\d+(?:v|w|mhz|ghz|mm|cm|m|l|kw)?", w)]


_MODEL_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def car_pricing_blocker(identity):
    """Keep ambiguous vehicle identity/condition out of automatic pricing."""
    if identity.get("kind") != "car":
        return ""
    query = identity.get("search_query") or identity.get("name", "")
    if not isinstance(query, str) or len(set(_MODEL_YEAR.findall(query))) != 1:
        return "Tikslūs automobilio metai nepatvirtinti. Aprašymas išsaugotas, bet kainoms reikia tikslių metų."
    if identity.get("condition") not in ("new", "used"):
        return "Automobilio būklė nepatvirtinta. Aprašymas išsaugotas, bet prieš vertindami patikrinkite, ar automobilis važiuoja ir ar galioja techninė apžiūra."
    return ""


def _specific(identity):
    query = identity.get("search_query") or identity.get("name", "")
    if identity.get("confidence") == "low":
        return False
    # A family alone ("Sepura TETRA radio", "BMW hose") has no precise value.
    return bool(_codes(identity)) or len(set(_specific_words(query))) >= 2


def _single_exact(identity):
    """One offer needs an actual model/OEM, rather than a broad family name."""
    if _codes(identity):
        return True
    query = _norm(identity.get("search_query") or identity.get("name", ""))
    words = _specific_words(query)
    model = any(len(word) >= 4 and re.search(r"[a-z]", word) and re.search(r"\d", word) for word in words)
    named_generation = len(set(words)) >= 2 and bool(re.search(r"\b(?:ii|iii|iv|vi|vii|viii|ix)\+?\b", query))
    return model or (named_generation and identity.get("kind") != "car")


def _code_in_text(code, text):
    compact = re.sub(r"[^a-z0-9]", "", _norm(code))
    return bool(compact and re.search(r"(?<![a-z0-9])" + r"[ ._-]*".join(map(re.escape, compact)) + r"(?![a-z0-9])", _norm(text)))


def _structured_identity_consistent(product, identity, title):
    """A seller's internal SKU is not an OEM; explicit model/MPN conflicts are."""
    model = product.get("model")
    if isinstance(model, dict):
        model = model.get("name")
    if isinstance(model, str):
        words = _specific_words(model.replace("-", " "))
        if any(not _code_in_text(word, title) for word in words):
            return False
        generations = set(re.findall(r"\b(?:ii|iii|iv|vi|vii|viii|ix|x)\+?(?![a-z0-9])", _norm(model)))
        title_generations = set(re.findall(r"\b(?:ii|iii|iv|vi|vii|viii|ix|x)\+?(?![a-z0-9])", _norm(title)))
        if generations and generations != title_generations:
            return False
    mpn = product.get("mpn")
    if isinstance(mpn, str) and mpn.strip():
        query = identity.get("search_query") or identity.get("name", "")
        codes = _codes(identity) + _specific_words(query)
        # A long observed part number can be compared with the manufacturer's
        # number. A short model such as SCC3 and a separate MPN may both be valid.
        known = [code for code in codes if len(re.sub(r"[^a-z0-9]", "", _norm(code))) >= 6 and re.search(r"\d", code)]
        if known and not any(re.sub(r"[^a-z0-9]", "", _norm(code)) == re.sub(r"[^a-z0-9]", "", _norm(mpn)) for code in known):
            return False
        # Some manufacturers use the model name plus a Roman generation as MPN.
        mpn_text = _norm(mpn).replace("-", " ")
        model_words = _specific_words(mpn_text)
        generations = set(re.findall(r"\b(?:ii|iii|iv|vi|vii|viii|ix|x)\+?(?![a-z0-9])", mpn_text))
        if generations and model_words and all(_code_in_text(word, title) for word in model_words):
            if generations != set(re.findall(r"\b(?:ii|iii|iv|vi|vii|viii|ix|x)\+?(?![a-z0-9])", _norm(title))):
                return False
    return True


def _extra_included_components(identity, description):
    """Do not value a bare unit from a bundle hidden only in its description."""
    query = _norm(identity.get("search_query") or identity.get("name", ""))
    for clause in re.split(r"[.;\n]|\b(?:but|bet|aber)\b", _norm(description)):
        # Explicit exclusions do not describe an included component. Remain
        # conservative for ambiguous mixed clauses rather than invent a price.
        if re.search(r"\b(?:without|not included|not supplied|sold separately|ohne|nicht enthalten|zonder|sin|sans|nepridedam\w*|neieina|neprideda\w*|nekomplektuojam\w*)\b", clause):
            continue
        included = bool(re.search(r"\b(?:includes?|included|including|comes with|supplied with|komplekte|pridedam\w*|ieina|inklusive|enthalt|incluye|inclus|geleverd met)\b", clause))
        if not included and re.search(r"\b(?:compatible|works with|requires?|for use with|suderinam\w*|tinka|kompatibel)\b", clause):
            continue
        included = included or bool(re.search(r"\b(?:with|su|met|mit|avec|con)\b", clause))
        flags = []
        for pattern in _ACCESSORIES[:-1]:
            matches = list(re.finditer(pattern, clause))
            if any(not re.search(r"\b(?:built.in|integrated|internal|integruot\w*|imontuot\w*)\s+(?:\w+\s+){0,2}$", clause[:match.start()]) for match in matches):
                flags.append(pattern)
        listed = len(flags) >= 2 and bool(re.search(r",|\b(?:and|ir|en|und|y|et)\b", clause))
        if (included or listed) and any(not re.search(pattern, query) for pattern in flags):
            return True
    return False


def _matching(identity, title, url):
    from auto_parts_server import matching_listing
    query = (identity.get("search_query") or identity.get("name", "")).strip()
    # Equivalent control-head names across languages do not make a whole radio.
    match_query = re.sub(_CONTROL_HEAD, "radio control head", _norm(query))
    match_title = re.sub(_CONTROL_HEAD, "radio control head", _norm(title))
    if not title or _unsuitable(title) or not matching_listing(match_query, match_title, "", url):
        return False
    q, t = _norm(query), _norm(title)
    bundle = r"\b(?:bundle|kit|set|komplekt\w*|lot|paket)\b"
    if bool(re.search(bundle, q)) != bool(re.search(bundle, t)):
        return False
    years = set(_MODEL_YEAR.findall(q))
    title_years = set(_MODEL_YEAR.findall(t))
    if identity.get("kind") == "car":
        # A generation range is not a single-year listing, even if it includes
        # the requested year. A year-month title still supplies one year.
        if len(years) != 1 or title_years != years:
            return False
    elif not years.issubset(title_years):
        return False
    packs = lambda value: set(re.findall(r"\b(\d+)\s*(?:vnt\.?|pcs|pieces|pack)\b", value)) - {"1"}
    if packs(q) != packs(t):
        return False
    for code in _codes(identity):
        if not _code_in_text(code, t):
            return False
    # Search URLs and adjacent recommendations must not supply model identity.
    # Treat magnetola as a category synonym, not a model token, for exact
    # VW RCD/RNS stereo queries. The title still needs the actual model and
    # an explicit stereo term; the accessory/bundle guards below still apply.
    vw_stereo = (
        re.search(r"\b(?:vw|volkswagen)\b", q)
        and re.search(r"\b(?:rcd|rns)[\s-]*\d{3}\b", q)
        and re.search(r"\b(?:magnetol\w*|radij\w*|radio|grotuv\w*|head\s+unit)\b", t)
    )
    for word in _specific_words(query):
        if vw_stereo and re.fullmatch(r"magnetol\w*", word):
            continue
        if not _code_in_text(word, t):
            return False
    for word in set(re.findall(r"\b(?:cb|tetra|uhf|vhf|dab|[ivx]{1,4}|\d+(?:v|w|mhz))\b", q)):
        if word == "tetra" and re.search(_CONTROL_HEAD, q) and re.search(_CONTROL_HEAD, t) and _single_exact(identity):
            continue
        if not re.search(r"\b" + re.escape(word) + r"\b", t):
            return False
    # TEDDY II and TEDDY II+ are different models, as are different generations.
    if re.search(r"\b(?:radij\w*|radio|stotel\w*|transceiver)\b", q):
        marks = lambda value: set(re.findall(r"\b(?:ii|iii|iv|vi|vii|viii|ix|x)\+?(?![a-z0-9])", value))
        if marks(q) != marks(t):
            return False
    for pattern in _ACCESSORIES:
        if bool(re.search(pattern, q)) != bool(re.search(pattern, t)):
            return False
    if re.search(r"\b(?:zarn\w*|hose\w*)\b", q) and not re.search(r"\b(?:zarn\w*|hose\w*)\b", t):
        return False
    if re.search(r"\b(?:vamzd\w*|pipe\w*|tube\w*)\b", q) and not re.search(r"\b(?:vamzd\w*|pipe\w*|tube\w*)\b", t):
        return False
    return True


def _date_valid(offer, now):
    for field in ("priceValidUntil", "validThrough", "validFrom"):
        raw = offer.get(field)
        if not raw:
            continue
        try:
            text = str(raw)
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                point = datetime.fromisoformat(text).date()
                if (field == "validFrom" and point > now.date()) or (field != "validFrom" and point < now.date()):
                    return False
            else:
                point = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if point.tzinfo is None:
                    return False
                if (field == "validFrom" and point > now) or (field != "validFrom" and point < now):
                    return False
        except (ValueError, TypeError):
            return False
    return True


def _piece_unit(node):
    if "unitCode" in node and node["unitCode"] not in ("C62", "H87", "EA"):
        return False
    if "unitText" in node:
        value = node["unitText"]
        if not isinstance(value, str) or _norm(value).strip().rstrip(".") not in (
                "vnt", "vienetas", "vienetai", "pc", "pcs", "piece", "pieces", "each", "unit", "units"):
            return False
    return True


def _single_purchase_quantity(quantity, *, reference):
    if not isinstance(quantity, dict) or not _piece_unit(quantity):
        return False
    values = {}
    for field in ("value", "minValue", "maxValue"):
        if field not in quantity:
            continue
        raw = quantity[field]
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            return False
        try:
            number = Decimal(str(raw).strip())
        except (InvalidOperation, ValueError):
            return False
        if not number.is_finite() or number < 0:
            return False
        values[field] = number
    if not values:
        return False
    exact = values.get("value")
    lower = values.get("minValue")
    upper = values.get("maxValue")
    if exact is not None and exact != 1:
        return False
    if (lower is not None and lower > 1) or (upper is not None and upper < 1):
        return False
    if reference:
        # A reference price must refer to exactly one item, not an interval
        # containing one alongside other possible quantities.
        return (exact == 1 or lower == upper == 1) and all(v == 1 for v in values.values())
    return True


def _offer(offer, product, title, now):
    if not isinstance(offer, dict) or "aggregateoffer" in _types(offer):
        return None
    if _types(offer) - {"offer", "offerforpurchase"}:
        return None
    if any(_seller_description_conflicts(offer.get(field, "")) for field in ("name", "description")):
        return None
    if _term(offer.get("availability", "")) not in _AVAILABLE or not _date_valid(offer, now):
        return None
    currency = str(offer.get("priceCurrency", "")).upper()
    if not re.fullmatch(r"[A-Z]{3}", currency) or offer.get("valueAddedTaxIncluded") is False:
        return None
    if offer.get("businessFunction") and _term(offer["businessFunction"]) != "sell":
        return None
    if re.search(r"\b(?:nuom\w*|rental|rent)\b", _norm(title)):
        return None
    amount = _cents(offer.get("price"), max_amount=1000000 if currency == "EUR" else 1000000000000)
    if amount is None:
        return None
    # Availability can be stale while structured inventory is already zero.
    # Schema.org QuantitativeValue accepts numeric strings as well as numbers.
    # Unknown quantities are not invented; explicit contradictory or malformed
    # quantities veto the offer instead of silently trusting InStock.
    stock = offer.get("inventoryLevel")
    if stock is not None:
        if not isinstance(stock, dict):
            return None
        quantities = {}
        for field in ("value", "minValue", "maxValue"):
            if field not in stock:
                continue
            raw = stock[field]
            if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
                return None
            try:
                quantity = Decimal(str(raw).strip())
            except (InvalidOperation, ValueError):
                return None
            if not quantity.is_finite() or quantity <= 0:
                return None
            quantities[field] = quantity
        lower, upper = quantities.get("minValue"), quantities.get("maxValue")
        exact = quantities.get("value")
        if ((lower is not None and upper is not None and lower > upper)
                or (exact is not None and lower is not None and exact < lower)
                or (exact is not None and upper is not None and exact > upper)):
            return None
    # A hose can be priced per metre, a vehicle per month, or a part only
    # in bulk. None is a comparable whole-item purchase price.
    spec = offer.get("priceSpecification", [])
    for part in [offer] + (spec if isinstance(spec, list) else [spec]):
        if not isinstance(part, dict) or part.get("valueAddedTaxIncluded") is False:
            return None
        if any(field in part for field in ("billingDuration", "billingStart", "billingIncrement")):
            return None
        if not _piece_unit(part):
            return None
        # A top-level Offer can also be explicitly marked as a range,
        # component, strikethrough or other non-current price. Do not treat
        # that amount as a verified whole-item sale price.
        if any(field in part for field in ("minPrice", "maxPrice", "priceComponent", "priceType")):
            return None
        if part is not offer:
            # Price specifications can carry a different amount/currency,
            # time window, deposit or component price. An ambiguous price
            # is not evidence of the full single-item purchase price.
            if _types(part) - {"pricespecification", "unitpricespecification"}:
                return None
            if not _date_valid(part, now):
                return None
            if "price" in part and _cents(part["price"], max_amount=1000000 if currency == "EUR" else 1000000000000) != amount:
                return None
            if "priceCurrency" in part and str(part["priceCurrency"]).upper() != currency:
                return None
        for field in ("referenceQuantity", "eligibleQuantity"):
            if field in part and not _single_purchase_quantity(part[field], reference=field == "referenceQuantity"):
                return None
    # Product and Offer can each declare condition. Neither may override a
    # contradictory (or explicitly unsupported) condition from the other.
    conditions = set()
    for node in (offer, product):
        if "itemCondition" not in node:
            continue
        value = _term(node["itemCondition"])
        if value not in _CONDITIONS:
            return None
        conditions.add(_CONDITIONS[value])
    if len(conditions) > 1:
        return None
    condition = next(iter(conditions), "unknown")
    text = _norm(" ".join((title, str(product.get("description", "")),
                           str(offer.get("name", "")), str(offer.get("description", "")))))
    nearly_new = bool(re.search(r"\b(?:like new|beveik nenaudot\w*|kaip nauj[asoi]\w*|lyg nauj[asoi]\w*|practicamente nuevo|como nuevo|casi nuevo|zo goed als nieuw|wie neu|comme neuf)\b", text))
    never_used = bool(re.search(r"\b(?:never used|not used|unused|nenaudot\w*|unbenutzt|ungebraucht)\b", text))
    used_text = re.sub(r"\b(?:never used|not used|unused|nenaudot\w*|unbenutzt|ungebraucht)\b", "", text)
    used = nearly_new or bool(re.search(r"\b(?:naudot\w*|used|second.hand|gebraucht\w*|gebruikt\w*|usad[oa]s?|segunda mano|occasion)\b", used_text))
    new = not nearly_new and (never_used or bool(re.search(r"\b(?:naujas|nauja|new|neu|nieuw|nuevo|nueva|neuf|neuve)\b", text)))
    if used and new or condition == "used" and new or condition == "new" and used:
        return None
    if condition == "unknown" and used != new:
        condition = "used" if used else "new"
    return amount, currency, condition


def _canonical_offer_url(url, page):
    """Use a unique, same-host canonical offer; aliases are not new offers."""
    canonical = url
    canonical_keys = set()
    for link in page.canonicals:
        if not isinstance(link, str) or not link.strip():
            raise ValueError("Invalid canonical URL")
        candidate = _url(urljoin(url, link))
        if urlsplit(candidate).hostname.removeprefix("www.") != urlsplit(url).hostname.removeprefix("www."):
            raise ValueError("Cross-host canonical URL")
        canonical_keys.add(_key(candidate))
        if len(canonical_keys) > 1:
            raise ValueError("Conflicting canonical URLs")
        if len(page.canonicals) == 1 or canonical == url:
            canonical = candidate
    return canonical


def _rejected_snapshot_key(url, html):
    """Identify a fetched but unverified alias without promoting its contents.

    A blocked or missing response is not a contradictory observation. A fetched
    document identifying the same listing, but failing the offer checks, must
    not be hidden behind another apparently active snapshot of that listing.
    """
    try:
        if not isinstance(html, str) or len(html) > MAX_PAGE_BYTES or re.search(r"cf-chl-", html[:100000], re.I):
            return None
        page = _Page()
        page.feed(html)
        canonical = _canonical_offer_url(_url(url), page)
        return _key(canonical)
    except (ValueError, TypeError, RecursionError, AttributeError):
        return None


def parse_product_page(url, html, identity, *, now=None):
    """Extract one current original Product offer; unsupported/ambiguous = None."""
    try:
        url = _url(url)
        now = now or datetime.now(timezone.utc)
        if not isinstance(html, str) or len(html) > MAX_PAGE_BYTES or re.search(r"cf-chl-", html[:100000], re.I):
            return None
        page = _Page()
        page.feed(html)
        # Never let active OpenGraph or another valid record override a
        # declared structured record that could not be fully interpreted.
        if page.sold or page.ambiguous_json or page._script is not None:
            return None
        canonical = _canonical_offer_url(url, page)
        target_keys = {_key(url), _key(canonical)}
        page_title = " ".join(page.h1).strip() or next(iter(page.meta.get("og:title", [])), "") or " ".join(page.title).strip()
        if page_title and _unsuitable(page_title):
            return None
        # Product-page descriptions can contradict otherwise valid offer metadata.
        # Never accept a healthy-price quote if the seller describes damage or an ended offer.
        for field in ("description", "og:description", "twitter:description", "product:description"):
            if any(_seller_description_conflicts(value) for value in page.meta.get(field, [])):
                return None
        for value in page.meta.get("product:availability", []):
            if _term(value) not in _AVAILABLE and _norm(value) not in ("in stock", "instock", "available"):
                return None
        nodes = [node for doc in page.json for node in _nodes(doc)]
        if any(_types(node) & {"itemlist", "productgroup"} for node in nodes):
            return None
        # A theme and an SEO plugin often repeat the same Product/SKU. Identical
        # records describe one offer; conflicting records remain ambiguous.
        products = list({json.dumps(node, sort_keys=True): node for node in nodes
                         if _types(node) & {"product", "car", "vehicle"}}.values())
        # A page may contain two non-identical records for the same product,
        # e.g. one stale InStock record and one current SoldOut record. An
        # invalid offer must not disappear before ambiguity is checked.
        matching_records = []
        for product in products:
            title = product.get("name", "")
            # A record explicitly identifying this listing is relevant even
            # when its title is missing or contradicts the requested model.
            # Otherwise a stale matching record could conceal a newer offer.
            links = []
            for link in (product.get("url"), product.get("mainEntityOfPage")):
                if isinstance(link, dict):
                    link = link.get("@id", link.get("url"))
                if isinstance(link, str):
                    links.append(_key(urljoin(canonical, link)))
            # Explicitly unrelated recommendations are not the current offer.
            # An unlinked record could still be a competing version of it.
            if any(link in target_keys for link in links) or (
                    not links and isinstance(title, str) and _matching(identity, title, canonical)):
                matching_records.append(product)
        if len(matching_records) > 1:
            return None
        candidates = []
        for product in products:
            title = product.get("name", "")
            if not isinstance(title, str) or not _matching(identity, title, canonical):
                continue
            if _seller_description_conflicts(product.get("description", "")):
                continue
            if not _structured_identity_consistent(product, identity, title):
                continue
            if _extra_included_components(identity, str(product.get("description", ""))):
                continue
            links = [product.get("url"), product.get("mainEntityOfPage")]
            linked = False
            for link in links:
                if isinstance(link, dict):
                    link = link.get("@id", link.get("url"))
                if isinstance(link, str):
                    if _key(urljoin(canonical, link)) not in target_keys:
                        break
                    linked = True
            else:
                if not linked and (len(products) != 1 or not page_title or not _matching(identity, page_title, canonical)):
                    continue
                if page_title and not _matching(identity, page_title, canonical):
                    continue
                offers = product.get("offers", [])
                offers = offers if isinstance(offers, list) else [offers]
                values = []
                for offer in offers:
                    if isinstance(offer, dict) and any(
                            _extra_included_components(identity, str(offer.get(field, "")))
                            for field in ("name", "description")):
                        values = []
                        break
                    parsed = _offer(offer, product, title, now)
                    if parsed is None:
                        values = []
                        break
                    if isinstance(offer.get("url"), str) and _key(urljoin(canonical, offer["url"])) not in target_keys:
                        values = []
                        break
                    values.append(parsed)
                if values and len(set(values)) == 1:
                    candidates.append((title, *values[0], "jsonld_offer"))
        if len(candidates) != 1:
            # Do not let metadata override conflicting/sold/range JSON-LD offers.
            if products or len(candidates) > 1:
                return None
            if page.meta.get("og:type") != ["product"] or not _matching(identity, page_title, canonical):
                return None
            amounts = page.meta.get("product:price:amount", [])
            currencies = page.meta.get("product:price:currency", [])
            availability = page.meta.get("product:availability", [])
            if len(amounts) != 1 or len(currencies) != 1 or len(availability) != 1:
                return None
            available = availability[0]
            if _norm(available) in ("in stock", "available"):
                available = "InStock"
            offer = {"price": amounts[0], "priceCurrency": currencies[0], "availability": available,
                     }
            metadata_condition = next(iter(page.meta.get("product:condition", [])), None)
            if metadata_condition is not None:
                value = _term(metadata_condition)
                offer["itemCondition"] = value + "condition" if value in ("used", "new", "refurbished") else value
            parsed = _offer(offer, {}, page_title, now)
            if not parsed:
                return None
            candidates = [(page_title, *parsed, "product_meta")]
        title, cents, currency, condition, evidence = candidates[0]
        # OpenGraph and JSON-LD often come from different plugins. A conflicting
        # condition is not reliable evidence, even when the price agrees.
        for value in page.meta.get("product:condition", []):
            term = _term(value)
            if term in ("used", "new", "refurbished"):
                term += "condition"
            if _CONDITIONS.get(term) != condition or term not in _CONDITIONS:
                return None
        metadata_prices = {_cents(value) for value in page.meta.get("product:price:amount", [])}
        if metadata_prices and metadata_prices != {cents}:
            return None
        if page.meta.get("product:price:currency") and {x.upper() for x in page.meta["product:price:currency"]} != {currency}:
            return None
        return {"title": title[:300], "url": canonical, "price": cents / 100, "currency": currency,
                "condition": condition, "source": "product_page", "evidence": evidence,
                "observed_at": now.isoformat(), "verified": True, "active": True, "identity_match": "exact"}
    except (ValueError, TypeError, RecursionError, AttributeError):
        return None


def _lookup(query, deadline, *, permission=None):
    if permission is not None:
        permission()
    if time.monotonic() >= deadline:
        return []
    from ddgs import DDGS
    try:
        client = DDGS(timeout=min(6, max(1, deadline - time.monotonic())))
    except Exception as exc:
        logging.warning("AUTOVALTA automatic price lookup unavailable: %s", type(exc).__name__)
        return []
    # Provider initialization may take time. Do not send an inferred identity
    # after revocation or expiry, even if the executor guard previously passed.
    if permission is not None:
        permission()
    if time.monotonic() >= deadline:
        return []
    try:
        return list(client.text(query, region="lt-lt", max_results=12))
    except Exception as exc:
        logging.warning("AUTOVALTA automatic price lookup unavailable: %s", type(exc).__name__)
        return []


def _run(tasks, deadline):
    futures = [_POOL.submit(fn, *args) for fn, args in tasks]
    done, _ = wait(futures, timeout=max(0, deadline - time.monotonic()))
    output = []
    for future in futures:
        if future in done:
            try:
                output.append(future.result())
            except Exception:
                pass
        else:
            future.cancel()
    return output


def estimate(identity, *, permission=None):
    """Return a reviewable median + 80% suggestion, or honest missing-price state.

    A private recognition job may supply an authorization fence. Recheck it
    between search and page retrieval and inside each pooled task, so work
    waiting for an executor slot cannot begin after the owner cancels it.
    Requests already dispatched cannot be recalled.
    """
    def run_stage(tasks, stage_deadline):
        if permission is None:
            return _run(tasks, stage_deadline)
        permission()
        def guarded(fn, args):
            permission()
            if time.monotonic() >= min(stage_deadline, args[1]):
                return None
            if fn is _fetch_page or fn is _lookup:
                return fn(*args, permission=permission)
            return fn(*args)
        results = _run([(guarded, (fn, args)) for fn, args in tasks], stage_deadline)
        permission()
        return results

    result = {"market": None, "quick": None, "sources": [], "pricing_state": "needs_price",
              "notice": "Lietuvos rinkai skirtose .lt svetainėse nepavyko patikrinti tinkamo aktyvaus tos pačios prekės pasiūlymo eurais. Kaina nespėjama; patikslinkite modelį arba kainą prieš tvirtindami."}
    if not isinstance(identity, dict):
        return result
    query = identity.get("search_query") or identity.get("name", "")
    if not isinstance(query, str) or not 3 <= len(query.strip()) <= 200:
        return result
    car_blocker = car_pricing_blocker(identity)
    if car_blocker:
        result["notice"] = car_blocker
        return result
    if not _specific(identity):
        result["notice"] = "Tikslus modelis ar detalės kodas nepakankamai aiškus, todėl rinkos kaina nespėjama. Patikslinkite modelį arba įkelkite jo etiketės nuotrauką."
        return result
    condition = identity.get("condition")
    if condition not in ("new", "used", "used_unknown"):
        result["notice"] = "Prekės būklė nepakankamai aiški kainai palyginti. Patvirtinkite, ar prekė nauja, ar naudota; aprašymas išsaugotas."
        return result
    # The model's condition enum may contradict its own visible-damage notes.
    # An exact OEM and a used-condition flag do not establish usable condition.
    # Keep contradictory descriptions private and do not request healthy prices.
    condition_notes = " ".join(_without_explicit_no_defects(identity.get(field, "")) for field in
                               ("name", "description", "search_query"))
    uncertainties = identity.get("uncertainties", [])
    if isinstance(uncertainties, list):
        condition_notes += " " + " ".join(_without_explicit_no_defects(note) for note in uncertainties)
    if (_RECOGNITION_DAMAGE.search(_norm(condition_notes)) or _DAMAGED_GLOBAL.search(_norm(condition_notes))):
        result["notice"] = "Atpažinimo aprašyme minima galima žala ar gedimas. Tvarkingų prekių kainos netinka; patikrinkite tokios pačios būklės skelbimus ir įveskite kainas rankiniu būdu."
        return result
    deadline = time.monotonic() + MAX_SECONDS
    query = query.strip()
    for code in _codes(identity):
        if re.sub(r"[^a-z0-9]", "", _norm(code)) not in re.sub(r"[^a-z0-9]", "", _norm(query)):
            query += " " + code
    # Query the Lithuanian market in two forms; filter actual URLs as well.
    # Search-engine region/site hints alone cannot enforce market scope.
    generations = re.findall(r"\b(?:ii|iii|iv|vi|vii|viii|ix)\+?\b", _norm(query))
    model_terms = " ".join(dict.fromkeys(_specific_words(query) + generations + _codes(identity)))
    condition_term = "new" if condition == "new" else "used"
    local_condition = "naujas" if condition == "new" else "naudotas"
    queries = [query + " kaina " + condition_term + " site:.lt",
               model_terms + " " + local_condition + " kaina " + condition_term + " site:.lt"]
    # Exact OEM results are frequently indexed without Lithuanian item names
    # or explicit condition words (for example English-language listings on
    # Lithuanian-market platforms). Search the confirmed code independently.
    # This is discovery only: every original page must still pass the same
    # identity, condition, availability, currency and canonical checks.
    codes = list(dict.fromkeys(_codes(identity)))
    if len(codes) == 1 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{3,39}", codes[0]) and re.search(r"\d", codes[0]):
        queries.append('"' + codes[0] + '" site:.lt')
    # Keep time for original pages after slower engines.
    search_deadline = min(deadline - 15, time.monotonic() + SEARCH_SECONDS)
    batches = run_stage([(_lookup, (q, search_deadline)) for q in queries], search_deadline)
    urls, seen, search_leads = [], set(), []
    # Interleave results so one broad search cannot consume all original-page
    # slots before the more precise OEM search is considered.
    batches = [batch for batch in batches if isinstance(batch, list)]
    for rank in range(max((len(batch) for batch in batches), default=0)):
        for batch in batches:
            if rank >= len(batch):
                continue
            hit = batch[rank]
            if not isinstance(hit, dict):
                continue
            try:
                url = _url(hit.get("href", ""))
                key = _key(url)
            except (TypeError, ValueError):
                continue
            if lithuanian_offer_url(url) and key not in seen:
                seen.add(key)
                urls.append(url)
                title = hit.get("title")
                if isinstance(title, str) and title.strip() and not any(ord(c)<32 for c in title):
                    # A search result is a navigation lead, not price evidence.
                    # Never copy its snippet price, currency, condition or flags.
                    search_leads.append(dict(url=url, title=title.strip()[:300], verified=False))
    pages = run_stage([(_fetch_page, (url, min(deadline, time.monotonic() + 8))) for url in urls[:MAX_PAGES]], deadline)
    sources, observed = [], {}
    conflicting_keys = set()
    rejected_keys = set()
    for page in pages:
        if not isinstance(page, tuple) or len(page) != 2:
            continue
        # A local search hit can redirect abroad. Check the final URL and canonical
        # offer again, and never convert foreign currencies into local prices.
        if not lithuanian_offer_url(page[0]):
            continue
        source = parse_product_page(page[0], page[1], identity)
        if not source or source["currency"] != "EUR" or not lithuanian_offer_url(source["url"]):
            rejected = _rejected_snapshot_key(page[0], page[1])
            if rejected is not None:
                rejected_keys.add(rejected)
            continue
        key = _key(source["url"])
        snapshot = (_cents(source["price"]), source["condition"],
                    " ".join(source["title"].casefold().split()))
        earlier = observed.setdefault(key, set())
        if snapshot in earlier:
            continue
        # Distinct search hits can resolve to the same canonical listing.
        # Do not let network completion order decide which price or condition wins.
        if earlier:
            conflicting_keys.add(key)
        earlier.add(snapshot)
        sources.append(_eur_source(source, deadline))
    # A rejected snapshot of an otherwise verified listing (for example
    # SoldOut, wrong currency or ambiguous price) also invalidates the quote.
    # This is independent of the order in which the requests completed.
    conflicting_keys.update(rejected_keys.intersection(observed))
    if conflicting_keys:
        # Keep links for review, but a contradictory original listing is
        # not verified evidence. Do not pass either observed price to callers.
        result["sources"] = [
            dict(url=source["url"], title=source["title"], verified=False)
            if _key(source["url"]) in conflicting_keys else source
            for source in sources
        ]
        result["notice"] = "To paties skelbimo kainos, būklė arba pavadinimai prieštarauja vieni kitiems. Kaina nepatvirtinta; patikrinkite šaltinį."
        return result
    wanted = "new" if identity.get("condition") == "new" else "used"
    comparable = [source for source in sources if source["condition"] == wanted and source.get("price") is not None]
    result["sources"] = comparable if comparable else sources if sources else search_leads[:MAX_PAGES]
    if not comparable or (len(comparable) == 1 and not _single_exact(identity)):
        if sources:
            result["notice"] = "Rasti originalūs pasiūlymai eurais, tačiau trūksta tikslaus modelio arba tinkamos būklės. Naujų ir naudotų prekių kainos nesumaišytos."
        if not sources and search_leads:
            result["notice"] += " Paieškos nuorodos pateikiamos tik peržiūrai; jų kainos ir aktyvumas nepatikrinti."
        return result
    values = sorted(_cents(source["price"]) for source in comparable)
    if values[-1] > values[0] * Decimal("2.5"):
        result["notice"] = "Patikrintų pasiūlymų kainos labai skiriasi. Prieš nustatant kainą reikia patikslinti komplektaciją ir būklę."
        return result
    n = len(values)
    median = (values[(n - 1) // 2] + values[n // 2] + 1) // 2
    quick = max(1, (median * 80 + 50) // 100)
    notice = ("Preliminari kaina pagal vieną tikslų aktyvų tos pačios prekės ir būklės pasiūlymą. " if n == 1 else
              "Orientacinė kaina pagal patikrintų originalių pasiūlymų medianą. ")
    notice += "Greito pardavimo pasiūlymas – 80 % jos. Palygintos Lietuvos rinkai skirtos .lt svetainės; pardavėjo fizinė vieta nepatvirtinta. Tai prašomos, ne įvykusių pardavimų kainos; pristatymas neįskaičiuotas. Prieš įrašydami patvirtinkite būklę ir komplektaciją."
    result.update(market=median / 100, quick=quick / 100, pricing_state="ready",
                  preliminary=n == 1, comparable_count=n, notice=notice)
    return result
