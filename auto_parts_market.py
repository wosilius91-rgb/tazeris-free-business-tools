"""Conservative, read-only Lithuanian offer comparison for private valuations.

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
import re
import socket
import ssl
import time
import unicodedata
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit


MAX_SECONDS = 20
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_PAGES = 8
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="autovalta-market")
_HOSTS = frozenset({
    "rrr.lt", "srotas24.lt", "autoplius.lt", "m.autoplius.lt", "autogidas.lt",
    "skelbiu.lt", "alio.lt", "varle.lt", "pigu.lt", "lemona.lt", "rcl.lt",
    "anodas.lt", "rde.lt", "senukai.lt", "1a.lt", "ermitazas.lt", "avitela.lt",
})
_TRACKING = {"fbclid", "gclid", "msclkid"}
_REDIRECT_KEYS = {"url", "redirect", "redirect_url", "target", "next", "dest", "destination"}
_AVAILABLE = {"instock", "limitedavailability", "onlineonly", "instoreonly"}
_CONDITIONS = {"usedcondition": "used", "newcondition": "new", "refurbishedcondition": "refurbished"}
_ACCESSORIES = (
    r"\b(?:anten\w*|aerial\w*)\b",
    r"\b(?:mikrofon\w*|microphone\w*)\b",
    r"\b(?:remel\w*|laikikl\w*|tvirtinim\w*|bracket\w*|mount\w*|holder\w*|frame\w*)\b",
    r"\b(?:adapter\w*|perejim\w*)\b",
    r"\b(?:kabel\w*|cable\w*|laid\w*)\b",
    r"\b(?:dangtel\w*|cover\w*|case\w*)\b",
    r"\b(?:apkab\w*|clamp\w*)\b",
    r"\b(?:valdymo\s+pult\w*|control\s+head\w*|control\s+panel\w*)\b",
)
_GENERIC_WORDS = frozenset("""
    naudotas naudota naudoti naudotos naujas nauja originalus originali original
    used new condition automobilis automobilio automobilinis automobiline
    automobiliu autodetale detale dalis parduodamas parduodama kaina kainos
    radijo radijas rysio stotele stotis radio transceiver terminal terminalas
    tetra cb am fm uhf vhf dab valdymo pultas control head panel
    zarna zarnos hose vamzdis vamzdelis pipe tube ausinimo cooling radiator
    zibintas zibintai lempa lempute sviesa headlight taillight headlamp lamp light
    priekinis priekinio priekine galinis galinio galine kairys kairysis kaire
    desinys desinysis desine front rear left right virsutinis apatinis upper lower
    komplektas komplekte set kit juodas juoda black baltas balta white
    eur euro lietuva lietuvoje lt the for with and pagal preke item product
""".split())
_FAMILY_WORD = re.compile(r"^(?:radij|stotel|stoti|zarn|zibint|vamzd|au[sš]in|priekin|galin|kair|desin|naudot|nauj|original|automobil)\w*$")
_ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}
_SOLD_TEXT = re.compile(r"^(?:parduota|parduotas|preke\s+(?:isparduota|nebeturime)|skelbimas\s+(?:neaktyvus|pasibaiges)|sold\s*out|out\s*of\s*stock)$")


def _norm(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value).casefold()) if not unicodedata.combining(c))


def _term(value):
    if isinstance(value, dict):
        value = value.get("@id", "")
    return re.split(r"[/#]", str(value).rstrip("/"))[-1].casefold()


def _url(value):
    """Only exact, reviewed public market hosts and ordinary HTTPS page URLs."""
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        raise ValueError("Invalid market URL")
    p = urlsplit(value)
    host = (p.hostname or "").lower().removeprefix("www.")
    if p.scheme != "https" or p.username or p.password or p.port not in (None, 443) or host not in _HOSTS:
        raise ValueError("Unsupported market host")
    if p.path in ("", "/") or re.search(r"/(?:search|paieska|redirect|proxy|login|prisijungti)(?:[/.]|$)", p.path, re.I):
        raise ValueError("Not a product page")
    params = parse_qsl(p.query, keep_blank_values=True)
    if any(k.casefold() in _REDIRECT_KEYS for k, _ in params):
        raise ValueError("Redirect parameter")
    params = [(k, v) for k, v in params if not k.casefold().startswith("utm_") and k.casefold() not in _TRACKING]
    return urlunsplit(("https", p.hostname.lower(), p.path, urlencode(params), ""))


def _key(url):
    from auto_parts_domain import comparable_listing_key
    return comparable_listing_key(_url(url))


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


def _fetch_page(url, deadline):
    """Fetch one small public HTML page, validating every redirect and DNS answer."""
    current = _url(url)
    for _ in range(3):
        if time.monotonic() >= deadline:
            return None
        p = urlsplit(current)
        address = _public_address(p.hostname)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        connection = _PinnedHTTPS(p.hostname, address, min(4, remaining))
        try:
            target = urlunsplit(("", "", p.path, p.query, ""))
            connection.request("GET", target, headers={
                "User-Agent": "AUTOVALTA/1.0 (private product price comparison)",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "lt,en;q=0.5",
                "Accept-Encoding": "identity",
            })
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                current = _url(urljoin(current, response.getheader("Location", "")))
                continue
            if response.status != 200:  # Includes challenges, throttling and login walls.
                return None
            content_type = response.getheader("Content-Type", "").lower()
            if content_type.split(";")[0].strip() not in ("text/html", "application/xhtml+xml"):
                return None
            if response.getheader("Content-Encoding", "identity").lower() not in ("", "identity"):
                return None
            length = response.getheader("Content-Length")
            if length and (not length.isdigit() or int(length) > MAX_PAGE_BYTES):
                return None
            chunks, size = [], 0
            while size <= MAX_PAGE_BYTES:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                if connection.sock:
                    connection.sock.settimeout(min(3, remaining))
                chunk = response.read(min(65536, MAX_PAGE_BYTES + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            if size > MAX_PAGE_BYTES:
                return None
            charset = re.search(r"charset=[\"']?([a-z0-9._-]+)", content_type)
            try:
                html = b"".join(chunks).decode(charset.group(1) if charset else "utf-8", errors="replace")
            except LookupError:
                return None
            return current, html
        finally:
            connection.close()
    return None


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.canonical = None
        self.json = []
        self.h1 = []
        self.title = []
        self.sold = False
        self._script = None
        self._h1 = False
        self._title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self._skip += 1
            if a.get("type", "").lower().split(";")[0] == "application/ld+json":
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
            self.canonical = a.get("href")

    def handle_endtag(self, tag):
        if tag == "script":
            if self._script is not None:
                raw = "".join(self._script).strip()
                if len(raw) <= 512000:
                    try:
                        self.json.append(json.loads(raw))
                    except (ValueError, RecursionError):
                        pass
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
        if _SOLD_TEXT.fullmatch(_norm(data.strip())):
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


def _cents(value):
    if isinstance(value, bool) or not isinstance(value, (str, float, int, Decimal)):
        return None
    raw = re.sub(r"[ \u00a0\u202f]", "", str(value))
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
        if not amount.is_finite() or not 0 < amount <= 1000000:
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


def _specific(identity):
    query = identity.get("search_query") or identity.get("name", "")
    if identity.get("confidence") == "low":
        return False
    if identity.get("kind") == "car" and not re.search(r"\b(?:19|20)\d{2}\b", query):
        return False
    # A family alone ("Sepura TETRA radio", "BMW hose") has no precise value.
    return bool(_codes(identity)) or len(set(_specific_words(query))) >= 2


def _matching(identity, title, url):
    from auto_parts_server import matching_listing, unsuitable_comparison
    query = (identity.get("search_query") or identity.get("name", "")).strip()
    if not title or unsuitable_comparison(title) or not matching_listing(query, title, "", url):
        return False
    q, t = _norm(query), _norm(title)
    for year in re.findall(r"\b(?:19|20)\d{2}\b", q):
        if not re.search(r"\b" + year + r"\b", t):
            return False
    packs = lambda value: set(re.findall(r"\b(\d+)\s*(?:vnt\.?|pcs|pieces|pack)\b", value)) - {"1"}
    if packs(q) != packs(t):
        return False
    for code in _codes(identity):
        compact = re.sub(r"[^a-z0-9]", "", _norm(code))
        if not compact or not re.search(r"(?<![a-z0-9])" + r"[ ._-]*".join(map(re.escape, compact)) + r"(?![a-z0-9])", t):
            return False
    # Search URLs and adjacent recommendations must not supply model identity.
    for word in _specific_words(query):
        if not re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", t):
            return False
    for word in set(re.findall(r"\b(?:cb|tetra|uhf|vhf|dab|[ivx]{1,4}|\d+(?:v|w|mhz))\b", q)):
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


def _offer(offer, product, title, now):
    if not isinstance(offer, dict) or "aggregateoffer" in _types(offer):
        return None
    if _types(offer) - {"offer", "offerforpurchase"}:
        return None
    if _term(offer.get("availability", "")) not in _AVAILABLE or not _date_valid(offer, now):
        return None
    if str(offer.get("priceCurrency", "")).upper() != "EUR" or offer.get("valueAddedTaxIncluded") is False:
        return None
    if offer.get("businessFunction") and _term(offer["businessFunction"]) != "sell":
        return None
    if re.search(r"\b(?:nuom\w*|rental|rent)\b", _norm(title)):
        return None
    amount = _cents(offer.get("price"))
    if amount is None:
        return None
    stock = offer.get("inventoryLevel")
    if isinstance(stock, dict) and isinstance(stock.get("value"), (int, float)) and stock["value"] <= 0:
        return None
    spec = offer.get("priceSpecification", [])
    for part in spec if isinstance(spec, list) else [spec]:
        if not isinstance(part, dict):
            continue
        if part.get("valueAddedTaxIncluded") is False:
            return None
        quantity = part.get("referenceQuantity", {})
        if isinstance(quantity, dict) and (quantity.get("value", 1) != 1 or quantity.get("unitCode", "C62") not in ("C62", "H87", "EA")):
            return None
    condition_value = _term(offer.get("itemCondition", product.get("itemCondition", "")))
    if condition_value and condition_value not in _CONDITIONS:
        return None
    condition = _CONDITIONS.get(condition_value, "unknown")
    if condition == "unknown":
        text = _norm(title + " " + str(product.get("description", "")))
        used, new = bool(re.search(r"\b(?:naudot\w*|used|second.hand)\b", text)), bool(re.search(r"\b(?:naujas|nauja|new)\b", text))
        if used != new:
            condition = "used" if used else "new"
    return amount, condition


def parse_product_page(url, html, identity, *, now=None):
    """Extract one current original Product offer; unsupported/ambiguous = None."""
    from auto_parts_server import unsuitable_comparison
    try:
        url = _url(url)
        now = now or datetime.now(timezone.utc)
        if not isinstance(html, str) or len(html) > MAX_PAGE_BYTES or re.search(r"cf-chl-", html[:100000], re.I):
            return None
        page = _Page()
        page.feed(html)
        if page.sold:
            return None
        canonical = _url(urljoin(url, page.canonical)) if page.canonical else url
        if urlsplit(canonical).hostname.removeprefix("www.") != urlsplit(url).hostname.removeprefix("www."):
            return None
        target_keys = {_key(url), _key(canonical)}
        page_title = " ".join(page.h1).strip() or next(iter(page.meta.get("og:title", [])), "") or " ".join(page.title).strip()
        if page_title and unsuitable_comparison(page_title):
            return None
        for value in page.meta.get("product:availability", []):
            if _term(value) not in _AVAILABLE and _norm(value) not in ("in stock", "instock", "available"):
                return None
        nodes = [node for doc in page.json for node in _nodes(doc)]
        if any(_types(node) & {"itemlist", "productgroup"} for node in nodes):
            return None
        products = [node for node in nodes if _types(node) & {"product", "car", "vehicle"}]
        candidates = []
        for product in products:
            title = product.get("name", "")
            if not isinstance(title, str) or not _matching(identity, title, canonical):
                continue
            if unsuitable_comparison(str(product.get("description", ""))):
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
            if len(amounts) != 1 or currencies != ["EUR"] or len(availability) != 1:
                return None
            available = availability[0]
            if _norm(available) in ("in stock", "available"):
                available = "InStock"
            offer = {"price": amounts[0], "priceCurrency": "EUR", "availability": available,
                     "itemCondition": next(iter(page.meta.get("product:condition", [])), "")}
            if offer["itemCondition"] in ("used", "new", "refurbished"):
                offer["itemCondition"] += "Condition"
            parsed = _offer(offer, {}, page_title, now)
            if not parsed:
                return None
            candidates = [(page_title, *parsed, "product_meta")]
        title, cents, condition, evidence = candidates[0]
        metadata_prices = {_cents(value) for value in page.meta.get("product:price:amount", [])}
        if metadata_prices and metadata_prices != {cents}:
            return None
        if page.meta.get("product:price:currency") and set(page.meta["product:price:currency"]) != {"EUR"}:
            return None
        return {"title": title[:300], "url": canonical, "price": cents / 100, "currency": "EUR",
                "condition": condition, "source": "product_page", "evidence": evidence,
                "observed_at": now.isoformat(), "verified": True}
    except (ValueError, TypeError, RecursionError, AttributeError):
        return None


def _lookup(query, deadline):
    if time.monotonic() >= deadline:
        return []
    from ddgs import DDGS
    try:
        return list(DDGS(timeout=min(6, max(1, deadline - time.monotonic()))).text(query, region="lt-lt", max_results=12))
    except Exception:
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


def estimate(identity):
    """Return a reviewable median + 80% suggestion, or honest missing-price state."""
    result = {"market": None, "quick": None, "sources": [], "pricing_state": "needs_price",
              "notice": "Nepavyko patikrinti bent dviejų tinkamų tos pačios prekės pasiūlymų Lietuvos svetainėse. Kainą patikslinkite prieš tvirtindami."}
    if not isinstance(identity, dict):
        return result
    query = identity.get("search_query") or identity.get("name", "")
    if not isinstance(query, str) or not 3 <= len(query.strip()) <= 200:
        return result
    if not _specific(identity):
        result["notice"] = "Tikslus modelis ar detalės kodas nepakankamai aiškus, todėl rinkos kaina nespėjama. Patikslinkite modelį arba įkelkite jo etiketės nuotrauką."
        return result
    deadline = time.monotonic() + MAX_SECONDS
    query = query.strip()
    for code in _codes(identity):
        if re.sub(r"[^a-z0-9]", "", _norm(code)) not in re.sub(r"[^a-z0-9]", "", _norm(query)):
            query += " " + code
    queries = [query + " kaina site:lt", query + " site:skelbiu.lt"]
    batches = _run([(_lookup, (q, deadline)) for q in queries], deadline)
    urls, seen = [], set()
    for batch in batches:
        if not isinstance(batch, list):
            continue
        for hit in batch:
            if not isinstance(hit, dict):
                continue
            try:
                url = _url(hit.get("href", ""))
                key = _key(url)
            except (TypeError, ValueError):
                continue
            if key not in seen:
                seen.add(key)
                urls.append(url)
    pages = _run([(_fetch_page, (url, min(deadline, time.monotonic() + 8))) for url in urls[:MAX_PAGES]], deadline)
    sources, seen = [], set()
    for page in pages:
        if not isinstance(page, tuple) or len(page) != 2:
            continue
        source = parse_product_page(page[0], page[1], identity)
        if source and _key(source["url"]) not in seen:
            seen.add(_key(source["url"]))
            sources.append(source)
    wanted = "new" if identity.get("condition") == "new" else "used"
    comparable = [source for source in sources if source["condition"] == wanted]
    result["sources"] = comparable if len(comparable) >= 2 else sources
    if len(comparable) < 2:
        if sources:
            result["notice"] = "Rasti originalūs pasiūlymai, tačiau nepakanka bent dviejų tos pačios prekės ir tinkamos būklės kainų. Naujų ir naudotų prekių kainos nesumaišytos."
        return result
    values = sorted(_cents(source["price"]) for source in comparable)
    if values[-1] > values[0] * Decimal("2.5"):
        result["notice"] = "Patikrintų pasiūlymų kainos labai skiriasi. Prieš nustatant kainą reikia patikslinti komplektaciją ir būklę."
        return result
    n = len(values)
    median = (values[(n - 1) // 2] + values[n // 2] + 1) // 2
    quick = max(1, (median * 80 + 50) // 100)
    result.update(market=median / 100, quick=quick / 100, pricing_state="ready",
                  notice="Orientacinė kaina pagal patikrintų originalių pasiūlymų medianą. Greito pardavimo pasiūlymas – 80 % jos. Tai prašomos, ne įvykusių pardavimų kainos; prieš įrašydami patvirtinkite būklę ir komplektaciją.")
    return result
