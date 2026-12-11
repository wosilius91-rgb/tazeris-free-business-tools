"""Pure inventory rules; no credentials or storage side effects."""
from datetime import datetime, timezone, timedelta
from calendar import monthrange
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

def money(value):
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or d > 1000000:
            raise ValueError("Neteisinga kaina")
        return int(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except (InvalidOperation, TypeError):
        raise ValueError("Neteisinga kaina") from None

def review_car_offer(asking_price, sdk):
    if type(asking_price) not in (int, float) or not isinstance(sdk, str):
        raise ValueError("Invalid car offer")
    amount = money(asking_price)
    code = sdk.strip().upper()
    if amount <= 0 or Decimal(str(asking_price)) * 100 != amount or not re.fullmatch(r"[A-Z]{8}", code):
        raise ValueError("Invalid asking price or SDK")
    return {"asking_price": amount / 100, "sdk": code, "sdk_reviewed": True}


def reviewed_car_offer(item):
    if item.get("kind") != "car" or item.get("sdk_reviewed") is not True:
        return None
    try:
        offer = review_car_offer(item.get("asking_price"), item.get("sdk"))
    except ValueError:
        return None
    return offer if offer["sdk"] == item.get("sdk") else None


def quick_sale_cents(market_cents):
    """The owner's chosen default is 20 percent below the suggested market price."""
    if type(market_cents) is not int or market_cents <= 0:
        raise ValueError("Neteisinga rinkos kaina")
    return max(1, (market_cents * 80 + 50) // 100)

def owner_prices(market, quick):
    """Explicit owner approval may correct a suggested price independently of sources."""
    if isinstance(market, bool) or isinstance(quick, bool):
        raise ValueError("Neteisinga kaina")
    m, q = money(market), money(quick)
    if not 0 < q <= m:
        raise ValueError("Rinkos ir greito pardavimo kainos turi būti teigiamos; greito pardavimo kaina negali viršyti rinkos kainos.")
    return m, q

def month_ago(now, months):
    year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
    return now.replace(year=year, month=month+1, day=min(now.day, monthrange(year, month+1)[1]))

def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Laiko zona privaloma")
    return dt.astimezone(timezone.utc)

def sale_timestamp(item, now=None):
    """Legacy missing, malformed or future sale dates are not factual sales."""
    value = item.get("sold_at")
    if not isinstance(value, str) or not value:
        return None
    try:
        sold = timestamp(value)
    except (ValueError, OverflowError):
        return None
    return sold if now is None or sold <= now else None


def public_visible(item, now):
    if item.get("status") == "available":
        return True
    if item.get("status") != "sold" or not item.get("sold_at"):
        return False
    sold = sale_timestamp(item, now)
    return sold is not None and now - timedelta(days=30) <= sold

def sale_amount_known(item):
    """A missing historical sale amount is not a zero-euro sale."""
    amount = item.get("actual_price_cents")
    return type(amount) is int and 0 <= amount <= 100000000


def sales_report(items, period, now):
    start = now - timedelta(days=7) if period == "7d" else month_ago(now, {"1m":1,"3m":3,"6m":6,"12m":12}[period])
    sales = [(i, sale_timestamp(i, now)) for i in items if i.get("status") == "sold"]
    rows = [i for i, sold in sales if sold is not None and start <= sold]
    known = [i for i in rows if sale_amount_known(i)]
    return {"count":len(rows), "revenue_cents":sum(i["actual_price_cents"] for i in known),
            "missing_sale_amount_count":len(rows)-len(known),
            "undated_sales_count":sum(sold is None for _, sold in sales),
            "start":start.isoformat(), "end":now.isoformat()}

def safe_source_url(url):
    """Normalize a public HTTPS evidence link without fetching it.

    Network consumers must additionally check DNS and pin every connection;
    this function is also used for owner-reviewed links, which are not fetched.
    """
    from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit, unquote
    import re
    if not isinstance(url,str) or not 1<=len(url)<=2048 or re.search(r'[\s\\\x00-\x1f\x7f]',url):
        raise ValueError('Netinkama skelbimo nuoroda')
    try:
        parsed=urlsplit(url)
        host=(parsed.hostname or '').lower().encode('idna').decode('ascii')
        if (parsed.scheme!='https' or parsed.username or parsed.password or parsed.port not in (None,443)
                or len(host)>253 or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})',host)
                or host.rsplit('.',1)[-1] in {'localhost','local','internal','invalid','test','example','onion','lan','home','arpa'}):
            raise ValueError('Reikalinga viešo skelbimo HTTPS nuoroda')
    except (ValueError,UnicodeError):
        raise ValueError('Reikalinga viešo skelbimo HTTPS nuoroda') from None
    path=unquote(parsed.path)
    if (path in ('','/') or re.search(r'[\\\x00-\x1f\x7f]',path)
            or re.search(r'/(?:search|paieska|redirect|proxy|login|prisijungti)(?:[/.]|$)',path,re.I)):
        raise ValueError('Reikalinga konkretaus skelbimo nuoroda')
    params=parse_qsl(parsed.query,keep_blank_values=True)
    if any(k.casefold() in {'url','redirect','redirect_url','target','next','dest','destination'} for k,_ in params):
        raise ValueError('Nukreipimo nuoroda netinka kaip kainos šaltinis')
    params=[(k,v) for k,v in params if not k.casefold().startswith('utm_') and k.casefold() not in {'fbclid','gclid','msclkid'}]
    return urlunsplit(('https',host,parsed.path,urlencode(params),''))

def comparable_listing_key(url):
    from urllib.parse import urlsplit, parse_qsl
    import re
    parsed=urlsplit(safe_source_url(url))
    host=(parsed.hostname or '').lower().removeprefix('www.')
    if host=='rrr.lt':
        match=re.fullmatch(r'/(?:autodalis|en/used-part)/([a-z0-9]+)(?:-[^/]+)?/?',parsed.path,re.I)
        if not match: raise ValueError('Reikalinga konkreti RRR detalės nuoroda')
        return (host,match.group(1).lower())
    if host in ('autoplius.lt','m.autoplius.lt'):
        match=re.fullmatch(r'/skelbimai/[^/]+-(\d+)\.html/?',parsed.path,re.I)
        if not match: raise ValueError('Reikalinga konkreti Autoplius.lt skelbimo nuoroda')
        return ('autoplius.lt',match.group(1))
    if host=='skelbiu.lt':
        match=re.fullmatch(r'/skelbimai/[^/]+-(\d+)\.html/?',parsed.path,re.I)
        if not match: raise ValueError('Reikalinga konkreti Skelbiu.lt skelbimo nuoroda')
        return (host,match.group(1))
    if re.fullmatch(r'ebay\.(?:com|co\.uk|de|fr|it|es|ie|com\.au|ca|at|be|nl|ch)',host):
        match=re.fullmatch(r'/itm/(?:[^/]+/)?(\d{9,15})/?',parsed.path)
        if not match: raise ValueError('Reikalinga konkretaus eBay skelbimo nuoroda')
        return ('ebay',match.group(1))
    # Display language and tracking do not create an independent offer.
    identity={'id','item','itemid','item_id','product','productid','product_id','pid','sku','offer'}
    query=tuple(sorted((k.lower(),v) for k,v in parse_qsl(parsed.query,keep_blank_values=True) if k.lower() in identity))
    return (host,parsed.path.rstrip('/'),query)

def validate_valuation(market, quick, sources):
    m, q = money(market), money(quick)
    if not 0 < q <= m:
        raise ValueError("Neteisingas rinkos ir greito pardavimo kainų santykis")
    if not isinstance(sources, list) or not 2 <= len(sources) <= 50:
        raise ValueError("Reikia 2–50 kainų šaltinių")
    urls = set()
    prices = []
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get("url"), str):
            raise ValueError("Netinkamas kainos šaltinis")
        if source.get("admin_confirmed") is not True:
            raise ValueError("Skelbimas nepatikrintas administratoriaus")
        if source.get("currency", "EUR") != "EUR":
            raise ValueError("Patvirtinamą kainą įveskite eurais; kitos valiutos suma nėra EUR kaina")
        url = source["url"]
        if len(url) > 2048 or any(ord(ch) < 32 for ch in url):
            raise ValueError("Netinkamas šaltinio adresas")
        key = comparable_listing_key(url)
        if key in urls:
            raise ValueError("Pasikartojantis skelbimas")
        urls.add(key)
        price = money(source.get("price"))
        if price <= 0:
            raise ValueError("Šaltinyje nenurodyta tinkama kaina")
        prices.append(price)
    prices.sort()
    # Do not call a widely dispersed set of comparable offers a verified quote.
    # An owner may still enter an explicitly manual price via owner_prices().
    if prices[-1]*2 > prices[0]*5:
        raise ValueError("Patikrintų skelbimų kainos labai skiriasi. Patikslinkite komplektaciją ir būklę arba įveskite savo kainą be patvirtintų šaltinių.")
    n = len(prices)
    expected_market = (prices[(n-1)//2] + prices[n//2] + 1)//2
    expected_quick = quick_sale_cents(expected_market)
    if (m, q) != (expected_market, expected_quick):
        raise ValueError("Kainos neatitinka patikrintų skelbimų skaičiavimo")
    return m, q
