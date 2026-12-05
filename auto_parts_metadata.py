"""Public page previews derived only from the same visible catalog as the website.

No crawler-specific bypass exists: private mode, inactive parts, hidden inventory
and expired sold listings never gain public metadata or image access here.
"""
import html
import json
import logging
import re
from urllib.parse import parse_qs
from uuid import UUID

import auto_parts_website as website
from auto_parts_domain import money
from auto_parts_origin import public_origin


PARTS_PATH = "/svetaine/dalys"
MAX_SITEMAP_URLS = 50000
_PHOTO = re.compile(r"/api/image/[0-9a-f]{64}\Z")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_TITLE = re.compile(br"<title\b[^>]*>.*?</title\s*>", re.I | re.S)
_OWNED_META = re.compile(
    br"<meta\b(?=[^>]*(?:name\s*=\s*['\"](?:description|robots|twitter:[\w:]+)['\"]"
    br"|property\s*=\s*['\"](?:og:[\w:]+|product:[\w:]+)['\"]))[^>]*>", re.I)
_CANONICAL = re.compile(br"<link\b(?=[^>]*rel\s*=\s*['\"]canonical['\"])[^>]*>", re.I)
_JSONLD = re.compile(br"<script\b(?=[^>]*type\s*=\s*['\"]application/ld\+json['\"])[^>]*>.*?</script\s*>", re.I | re.S)
_PAGES = {
    "/": ("Automobilių supirkimas", "Pateikite automobilio informaciją, aptarkite jo būklę ir pardavimo galimybes. Peržiūrėkite AUTOVALTA paslaugas ir prekių katalogą.", None),
    "/svetaine/supirkimas": ("Automobilių supirkimas", "Pasiūlykite automobilį: nurodykite modelį, metus, būklę, vietą ir pageidaujamą kainą. Apžiūros ir pardavimo sąlygos derinamos individualiai.", "buy"),
    "/svetaine/transportavimas": ("Automobilių transportavimas", "Pateikite automobilio pervežimo maršrutą, datą ir krovimo sąlygas. Pervežimo galimybė, kaina ir laikas patvirtinami individualiai.", "transport"),
    PARTS_PATH: ("Autodalys", "Peržiūrėkite parduodamas prekes, originalias nuotraukas, aprašymus ir kainas. Dėl suderinamumo ir įsigijimo pateikite konkrečios prekės užklausą.", "parts"),
    "/svetaine/kontaktai": ("Kontaktai", "AUTOVALTA kontaktai ir užklausos forma. Kreipkitės dėl automobilio supirkimo, teikiamų paslaugų ar katalogo prekės.", None),
    "/svetaine/privatumas": ("Privatumo informacija", "Kaip AUTOVALTA svetainėje saugomi ir naudojami užklausos kontaktai, aprašymas bei pridėtos nuotraukos. Kontaktai privatumo klausimams.", None),
}
_ALIASES = {"/svetaine": "/", "/svetaine/": "/", "/perziura": "/"}


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    value = " ".join("".join(c for c in value if c >= " " or c in "\r\n\t").split())
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def _item_id(value):
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


def _product_id(query):
    if len(query) > 8192:
        raise ValueError("Invalid query")
    values = parse_qs(query, keep_blank_values=True, max_num_fields=40).get("preke")
    if values is None:
        return None
    if len(values) != 1 or not (key := _item_id(values[0])):
        raise ValueError("Invalid item")
    return key


def _price(item):
    value = item.get("quick")
    if isinstance(value, bool):
        return None
    try:
        cents = money(value)
        return f"{cents // 100}.{cents % 100:02d}" if cents > 0 else None
    except (ValueError, TypeError):
        return None


def _photos(item, origin):
    from auto_parts_api import photo_paths
    try:
        return [origin + path for path in photo_paths(item) if _PHOTO.fullmatch(path)]
    except (ValueError, TypeError):
        return []


def _tag(key, value, attribute="property"):
    return '<meta ' + attribute + '="' + key + '" content="' + html.escape(value, quote=True) + '">'


def _document(template, *, title, description, canonical=None, image=None,
              image_alt="AUTOVALTA", indexable=False, product=None):
    # Operate only on the trusted document head; never alter customer text in the
    # body. Remove old metadata so a crawler cannot select a generic duplicate.
    head, separator, body = template.partition(b"</head>")
    if not separator:
        raise ValueError("Missing document head")
    for pattern in (_TITLE, _OWNED_META, _CANONICAL, _JSONLD):
        head = pattern.sub(b"", head)
    tags = ["<title>" + html.escape(title) + "</title>",
            _tag("description", description, "name"),
            _tag("robots", "index,follow" if indexable else "noindex,nofollow,noarchive", "name")]
    if canonical:
        tags.extend(['<link rel="canonical" href="' + html.escape(canonical, quote=True) + '">',
                     _tag("og:url", canonical), _tag("og:title", title),
                     _tag("og:description", description), _tag("og:type", "website"),
                     _tag("og:site_name", "AUTOVALTA"), _tag("og:locale", "lt_LT"),
                     _tag("twitter:title", title, "name"),
                     _tag("twitter:description", description, "name")])
        if image:
            tags.extend([_tag("og:image", image), _tag("og:image:secure_url", image),
                         _tag("og:image:alt", image_alt),
                         _tag("twitter:image", image, "name"),
                         _tag("twitter:image:alt", image_alt, "name")])
        large_image = product is not None and bool(product.get("image"))
        tags.append(_tag("twitter:card", "summary_large_image" if large_image else "summary", "name"))
    if product:
        # JSON encoding alone does not protect an HTML script boundary.
        encoded = json.dumps(product, ensure_ascii=False, separators=(",", ":"))
        for value, replacement in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"),
                                   ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
            encoded = encoded.replace(value, replacement)
        tags.append('<script type="application/ld+json">' + encoded + '</script>')
    return head + ("\n" + "\n".join(tags) + "\n").encode("utf-8") + separator + body


def _unavailable(template, status):
    if status == 401:
        title, description = "AUTOVALTA | Privati peržiūra", "Svetainės peržiūra prieinama prisijungus prie AUTOVALTA valdymo sistemos."
    elif status == 404:
        title, description = "Prekė nepasiekiama | AUTOVALTA", "Šios prekės viešame kataloge nėra. Peržiūrėkite kitas AUTOVALTA prekes arba susisiekite."
    else:
        title, description = "AUTOVALTA | Laikinai nepasiekiama", "Svetainės duomenų šiuo metu nepavyko įkelti. Pabandykite dar kartą."
    return status, _document(template, title=title, description=description), False


def render_public_page(template, path, query=""):
    """Return HTTP status, rendered bytes and indexing flag for a public route.

    The caller still enforces the normal private/login page gate. Rechecking the
    public setting here closes a launch-setting race and keeps this helper safe
    if reused by another route in the future.
    """
    try:
        current = website.config()
        if current.get("mode") != "public":
            return _unavailable(template, 401)
        origin = public_origin()
        path = _ALIASES.get(path, path)
        if path not in _PAGES:
            return _unavailable(template, 404)
        try:
            key = _product_id(query) if path == PARTS_PATH else None
        except ValueError:
            return _unavailable(template, 404)
        label, description, service = _PAGES[path]
        active = current.get("services", {}).get(service) is True if service else True
        brand = _text(current.get("name"), 80) or "AUTOVALTA"
        title, canonical = brand + " | " + label, origin + path
        image, image_alt, product = origin + "/autovalta-logo.png", brand, None
        if key:
            if not active:
                return _unavailable(template, 404)
            # catalog() performs the visibility filter and public-field projection.
            # Do not substitute load_item(), which includes private owner fields.
            item = next((entry for entry in website.catalog()["items"] if _item_id(entry.get("id")) == key), None)
            if item is None or not _text(item.get("name"), 160):
                return _unavailable(template, 404)
            name, detail = _text(item["name"], 160), _text(item.get("description"), 2500)
            price, photos = _price(item), _photos(item, origin)
            sold = item.get("status") == "sold"
            title = ("Parduota: " if sold else "") + name + " | " + brand
            canonical += "?preke=" + key
            price_text = "Kaina: " + price.replace(".", ",") + " €." if price else ""
            description = _text(" ".join(part for part in ("Parduota." if sold else price_text, detail or name) if part), 300)
            if photos:
                image, image_alt = photos[0], name
            product = {"@context": "https://schema.org", "@type": "Product",
                       "name": name, "url": canonical, "description": detail or name}
            if photos:
                product["image"] = photos
            if price:
                product["offers"] = {"@type": "Offer", "url": canonical,
                                     "price": price, "priceCurrency": "EUR",
                                     "availability": "https://schema.org/SoldOut" if sold else "https://schema.org/InStock"}
            # No inferred model, condition, delivery terms, rating or business
            # address is added; these are not part of the public stock contract.
        elif not active:
            description = label + " – paslauga šiuo metu neaktyvi. Dėl kitų teikiamų paslaugų kreipkitės AUTOVALTA kontaktais."
        return 200, _document(template, title=title, description=description,
                              canonical=canonical, image=image, image_alt=image_alt,
                              indexable=active, product=product), active
    except Exception as exc:
        # A failed lookup must not emit a misleading available-product card.
        logging.warning("AUTOVALTA public metadata unavailable: %s", type(exc).__name__)
        return _unavailable(template, 503)


def sitemap():
    """Return (status, XML bytes), containing active pages and visible stock only."""
    try:
        current = website.config()
        if current.get("mode") != "public":
            return 404, b"Not found"
        origin, urls = public_origin(), []
        for path, (_, _, service) in _PAGES.items():
            if not service or current.get("services", {}).get(service) is True:
                urls.append(origin + path)
        seen = set(urls)
        if current.get("services", {}).get("parts") is True:
            for item in website.catalog()["items"]:
                if len(urls) >= MAX_SITEMAP_URLS:
                    break
                key = _item_id(item.get("id"))
                # Recently sold items retain valid direct links, but sitemap
                # discovery focuses on stock a visitor can still inquire about.
                if key is None or item.get("status") != "available" or not _text(item.get("name"), 160):
                    continue
                url = origin + PARTS_PATH + "?preke=" + key
                if url not in seen:
                    urls.append(url)
                    seen.add(url)
        xml = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        xml += "".join("<url><loc>" + html.escape(url, quote=True) + "</loc></url>" for url in urls)
        return 200, (xml + "</urlset>").encode("utf-8")
    except Exception as exc:
        logging.warning("AUTOVALTA public sitemap unavailable: %s", type(exc).__name__)
        return 503, b"Temporarily unavailable"


def robots():
    """Allow only already-public image URLs beneath the otherwise private API."""
    if not website.public_enabled():
        return "User-agent: *\nDisallow: /\n"
    try:
        return ("User-agent: *\nDisallow: /valdymas\nDisallow: /api/\n"
                "Allow: /api/image/\nDisallow: /prices\nSitemap: " + public_origin() + "/sitemap.xml\n")
    except ValueError:
        return "User-agent: *\nDisallow: /\n"
