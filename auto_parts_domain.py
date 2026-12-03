"""Pure inventory rules; no credentials or storage side effects."""
from datetime import datetime, timezone, timedelta
from calendar import monthrange
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

def money(value):
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or d > 1000000:
            raise ValueError("Neteisinga kaina")
        return int(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except (InvalidOperation, TypeError):
        raise ValueError("Neteisinga kaina") from None

def month_ago(now, months):
    year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
    return now.replace(year=year, month=month+1, day=min(now.day, monthrange(year, month+1)[1]))

def timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Laiko zona privaloma")
    return dt.astimezone(timezone.utc)

def public_visible(item, now):
    if item.get("status") == "available":
        return True
    if item.get("status") != "sold" or not item.get("sold_at"):
        return False
    sold = timestamp(item["sold_at"])
    return month_ago(now, 1) <= sold <= now

def sales_report(items, period, now):
    start = now - timedelta(days=7) if period == "7d" else month_ago(now, {"1m":1,"3m":3,"6m":6,"12m":12}[period])
    rows = [i for i in items if i.get("status") == "sold" and i.get("sold_at") and start <= timestamp(i["sold_at"]) <= now]
    return {"count":len(rows), "revenue_cents":sum(i["actual_price_cents"] for i in rows), "start":start.isoformat(), "end":now.isoformat()}

def comparable_listing_key(url):
    from urllib.parse import urlsplit, parse_qsl
    import re
    parsed=urlsplit(url)
    host=(parsed.hostname or '').lower().removeprefix('www.')
    if parsed.scheme!='https' or not host.endswith('.lt') or parsed.username or parsed.password or parsed.port not in (None,443) or parsed.path in ('','/'):
        raise ValueError('Reikalinga originalaus Lietuvos skelbimo HTTPS nuoroda')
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
    query=tuple(sorted((k,v) for k,v in parse_qsl(parsed.query,keep_blank_values=True) if not k.lower().startswith('utm_') and k.lower() not in {'fbclid','gclid'}))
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
    n = len(prices)
    expected_market = (prices[(n-1)//2] + prices[n//2] + 1)//2
    expected_quick = (expected_market * 85 + 50)//100
    if (m, q) != (expected_market, expected_quick):
        raise ValueError("Kainos neatitinka patikrintų skelbimų skaičiavimo")
    return m, q
