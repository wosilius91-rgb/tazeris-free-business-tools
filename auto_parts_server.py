import os,json,re
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlparse,parse_qs
from ddgs import DDGS
import auto_parts_api
from decimal import Decimal, InvalidOperation

# Lithuanian listing amounts: never mistake the tail of 1 200 EUR for 200 EUR.
_NUMBER = r'(?:[0-9]{1,3}(?:[ \u00a0\u202f.][0-9]{3})+|[0-9]+)(?:[,.][0-9]{1,2})?'
_PRICE = re.compile(r'(?<![\w.,])(?:€[ \u00a0\u202f]*('+_NUMBER+r')(?![\w.,])|('+_NUMBER+r')[ \u00a0\u202f]*(?:€|EUR\b))', re.I)

# Ranges, starting prices and shipping fees are not individual item prices.
_PREFIX = re.compile(r'(?:\b(?:nuo|iki|from|starting at|pristatymas|pristatymo kaina|siuntimas|siuntimo kaina|shipping|delivery)\s*[:=]?\s*|\d\s*[-–—]\s*|\d\s*€\s*[-–—]\s*)
 values=set()
 for match in _PRICE.finditer(text):
  raw=next(v for v in match.groups() if v is not None)
  before=text[:match.start()];after=text[match.end():]
  if re.search(r'[0-9][ \u00a0\u202f]+
  raw=re.sub(r'[ \u00a0\u202f]','',raw)
  if ',' in raw:raw=raw.replace('.','').replace(',','.')
  elif re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{3})+',raw):raw=raw.replace('.','')
  elif raw.count('.')>1:continue
  try:
   value=Decimal(raw)
   if 1<=value<=10000:values.add(float(value))
  except InvalidOperation:continue
 return values

def lithuanian_listing_url(url):
 try:
  p=urlparse(url)
  return p.scheme=='https' and bool(p.hostname and p.hostname.lower().endswith('.lt')) and not p.username and not p.password and p.port in (None,443) and p.path not in ('','/')
 except (ValueError,TypeError):return False

def listing_key(url):
 try:
  p=urlparse(url);host=p.hostname.lower().removeprefix('www.')
  if host=='rrr.lt':
   m=re.fullmatch(r'/autodalis/([a-z0-9]+)(?:-[^/]+)?/?',p.path,re.I)
   return (host,m.group(1).lower()) if m else None
  if host=='skelbiu.lt':
   m=re.fullmatch(r'/skelbimai/[^/]+-(\d+)\.html/?',p.path,re.I)
   return (host,m.group(1)) if m else None
  from urllib.parse import parse_qsl
  return (host,p.path.rstrip('/'),tuple(sorted((k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid'))))
 except (ValueError,TypeError,AttributeError):return None

def matching_listing(q,title,body,url):
 tokens=[t for t in re.findall(r'[\w-]+',q.casefold()) if len(t)>=3]
 # Numeric OEM codes (including leading zeros) also require an exact primary match.
 # Short numbers such as model years remain descriptive tokens.
 identifiers=[t for t in tokens if (len(t)>=5 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)) or re.fullmatch(r'[0-9]{7,14}',t)]
 searchable=(title+' '+body).casefold()
 primary=(title+' '+urlparse(url).path).casefold()
 if identifiers and not any(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',primary) for t in identifiers):return False
 words=[t for t in tokens if t not in identifiers]
 if not identifiers and words and (sum(t in searchable for t in words)<min(2,len(words)) or not any(t in primary for t in words)):return False
 # When a code and descriptive terms are available, reject unrelated categories sharing the code.
 descriptive=[t for t in words if t.isalpha() and len(t)>=4]
 if identifiers and descriptive and not any(t in primary for t in descriptive):return False
 return True

def accumulate_listing(groups,key,url,title,body):
 # Search engines may return the same listing with stale or incomplete snippets.
 vals=snippet_prices(title) or snippet_prices(body)
 if key not in groups:
  groups[key]={'url':url,'title':title,'values':set()}
 groups[key]['values'].update(vals)
 if not groups[key]['title'] and title:groups[key]['title']=title

def summarize_listings(groups):
 prices=[];candidates=[]
 for item in groups.values():
  vals=item['values'];base=dict(url=item['url'],title=item['title'],verified=False)
  if len(vals)==1:prices.append(dict(base,price=next(iter(vals)),source='search_snippet'))
  elif len(candidates)<40:candidates.append(dict(base,price=None,source='search_candidate',conflicting_prices=len(vals)>1))
 prices.sort(key=lambda x:x['price'])
 return prices,candidates

class Handler(BaseHTTPRequestHandler):
 def send(self,status,data,kind):
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_POST(self):
  if not auto_parts_api.handle(self):self.send(404,b'Not found','text/plain')
 def do_GET(self):
  if auto_parts_api.handle(self):return
  p=urlparse(self.path)
  if p.path=='/':
   with open('auto_parts.html','rb') as f:self.send(200,f.read(),'text/html; charset=utf-8')
  elif p.path=='/auto-parts-workshop.webp':
   with open(os.path.join(os.path.dirname(__file__),'auto-parts-workshop.webp'),'rb') as f:
    self.send(200,f.read(),'image/webp')
  elif p.path=='/prices':
   # Price research is an administrator operation; do not expose costly searches publicly.
   if not auto_parts_api.admin(self):
    self.send(401,b'{"error":"Unauthorized"}','application/json');return
   q=parse_qs(p.query).get('q',[''])[0].strip()[:200]
   if len(q)<3:
    self.send(400,b'{"error":"Search query too short"}','application/json');return
   out=[];candidates=[];groups={}
   # Reject obviously unrelated search hits; snippets remain unverified evidence.
   try:
    if q:
     results=[]; failures=[]
     def lookup(request):
      query,region=request
      try:return DDGS(timeout=8).text(query,region=region,max_results=15)
      except Exception as e:
       failures.append(type(e).__name__);return []
     with ThreadPoolExecutor(max_workers=4) as pool:
      for batch in pool.map(lookup,[(q+' naudota detalė kaina €','lt-lt'),(q+' naudotos autodetalės parduoda €','lt-lt'),(q+' site:rrr.lt','lt-lt'),(q+' site:skelbiu.lt','lt-lt')]):results.extend(batch)
     for x in results:
      url=x.get('href','');title=x.get('title','');body=x.get('body','')
      if not lithuanian_listing_url(url):continue
      key=listing_key(url)
      if key is None or not matching_listing(q,title,body,url):continue
      accumulate_listing(groups,key,url,title,body)
    out,candidates=summarize_listings(groups)
    if q and not results and failures:
     self.send(503,json.dumps({'error':'Paieškos šaltiniai laikinai nepasiekiami','prices':[]}).encode(),'application/json');return
    self.send(200,json.dumps({'prices':out,'candidates':candidates,'verification':'unverified_search_snippets','notice':'Kainos rastos Lietuvos svetainių paieškos ištraukose; originalūs skelbimai nepatikrinti. Nevertinti kaip patvirtintų rinkos kainų.'}).encode(),'application/json')
   except Exception:self.send(503,b'{"error":"Paieska laikinai nepasiekiama","prices":[]}','application/json')
  else:self.send(404,b'Not found','text/plain')
if __name__=='__main__':
 from auto_parts_valuation_queue import apply_worker_results
 apply_worker_results()
 ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
,re.I)
_SUFFIX = re.compile(r'^\s*[-–—]\s*(?:€\s*)?\d',re.I)

def snippet_prices(text):
 values=set()
 for match in _PRICE.finditer(text):
  raw=next(v for v in match.groups() if v is not None)
  if re.search(r'[0-9][ \u00a0\u202f]+$',text[:match.start()]):continue
  raw=re.sub(r'[ \u00a0\u202f]','',raw)
  if ',' in raw:raw=raw.replace('.','').replace(',','.')
  elif re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{3})+',raw):raw=raw.replace('.','')
  elif raw.count('.')>1:continue
  try:
   value=Decimal(raw)
   if 1<=value<=10000:values.add(float(value))
  except InvalidOperation:continue
 return values

def lithuanian_listing_url(url):
 try:
  p=urlparse(url)
  return p.scheme=='https' and bool(p.hostname and p.hostname.lower().endswith('.lt')) and not p.username and not p.password and p.port in (None,443) and p.path not in ('','/')
 except (ValueError,TypeError):return False

def listing_key(url):
 try:
  p=urlparse(url);host=p.hostname.lower().removeprefix('www.')
  if host=='rrr.lt':
   m=re.fullmatch(r'/autodalis/([a-z0-9]+)(?:-[^/]+)?/?',p.path,re.I)
   return (host,m.group(1).lower()) if m else None
  if host=='skelbiu.lt':
   m=re.fullmatch(r'/skelbimai/[^/]+-(\d+)\.html/?',p.path,re.I)
   return (host,m.group(1)) if m else None
  from urllib.parse import parse_qsl
  return (host,p.path.rstrip('/'),tuple(sorted((k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid'))))
 except (ValueError,TypeError,AttributeError):return None

def matching_listing(q,title,body,url):
 tokens=[t for t in re.findall(r'[\w-]+',q.casefold()) if len(t)>=3]
 # Numeric OEM codes (including leading zeros) also require an exact primary match.
 # Short numbers such as model years remain descriptive tokens.
 identifiers=[t for t in tokens if (len(t)>=5 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)) or re.fullmatch(r'[0-9]{7,14}',t)]
 searchable=(title+' '+body).casefold()
 primary=(title+' '+urlparse(url).path).casefold()
 if identifiers and not any(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',primary) for t in identifiers):return False
 words=[t for t in tokens if t not in identifiers]
 if not identifiers and words and (sum(t in searchable for t in words)<min(2,len(words)) or not any(t in primary for t in words)):return False
 # When a code and descriptive terms are available, reject unrelated categories sharing the code.
 descriptive=[t for t in words if t.isalpha() and len(t)>=4]
 if identifiers and descriptive and not any(t in primary for t in descriptive):return False
 return True

def accumulate_listing(groups,key,url,title,body):
 # Search engines may return the same listing with stale or incomplete snippets.
 vals=snippet_prices(title) or snippet_prices(body)
 if key not in groups:
  groups[key]={'url':url,'title':title,'values':set()}
 groups[key]['values'].update(vals)
 if not groups[key]['title'] and title:groups[key]['title']=title

def summarize_listings(groups):
 prices=[];candidates=[]
 for item in groups.values():
  vals=item['values'];base=dict(url=item['url'],title=item['title'],verified=False)
  if len(vals)==1:prices.append(dict(base,price=next(iter(vals)),source='search_snippet'))
  elif len(candidates)<40:candidates.append(dict(base,price=None,source='search_candidate',conflicting_prices=len(vals)>1))
 prices.sort(key=lambda x:x['price'])
 return prices,candidates

class Handler(BaseHTTPRequestHandler):
 def send(self,status,data,kind):
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_POST(self):
  if not auto_parts_api.handle(self):self.send(404,b'Not found','text/plain')
 def do_GET(self):
  if auto_parts_api.handle(self):return
  p=urlparse(self.path)
  if p.path=='/':
   with open('auto_parts.html','rb') as f:self.send(200,f.read(),'text/html; charset=utf-8')
  elif p.path=='/auto-parts-workshop.webp':
   with open(os.path.join(os.path.dirname(__file__),'auto-parts-workshop.webp'),'rb') as f:
    self.send(200,f.read(),'image/webp')
  elif p.path=='/prices':
   # Price research is an administrator operation; do not expose costly searches publicly.
   if not auto_parts_api.admin(self):
    self.send(401,b'{"error":"Unauthorized"}','application/json');return
   q=parse_qs(p.query).get('q',[''])[0].strip()[:200]
   if len(q)<3:
    self.send(400,b'{"error":"Search query too short"}','application/json');return
   out=[];candidates=[];groups={}
   # Reject obviously unrelated search hits; snippets remain unverified evidence.
   try:
    if q:
     results=[]; failures=[]
     def lookup(request):
      query,region=request
      try:return DDGS(timeout=8).text(query,region=region,max_results=15)
      except Exception as e:
       failures.append(type(e).__name__);return []
     with ThreadPoolExecutor(max_workers=4) as pool:
      for batch in pool.map(lookup,[(q+' naudota detalė kaina €','lt-lt'),(q+' naudotos autodetalės parduoda €','lt-lt'),(q+' site:rrr.lt','lt-lt'),(q+' site:skelbiu.lt','lt-lt')]):results.extend(batch)
     for x in results:
      url=x.get('href','');title=x.get('title','');body=x.get('body','')
      if not lithuanian_listing_url(url):continue
      key=listing_key(url)
      if key is None or not matching_listing(q,title,body,url):continue
      accumulate_listing(groups,key,url,title,body)
    out,candidates=summarize_listings(groups)
    if q and not results and failures:
     self.send(503,json.dumps({'error':'Paieškos šaltiniai laikinai nepasiekiami','prices':[]}).encode(),'application/json');return
    self.send(200,json.dumps({'prices':out,'candidates':candidates,'verification':'unverified_search_snippets','notice':'Kainos rastos Lietuvos svetainių paieškos ištraukose; originalūs skelbimai nepatikrinti. Nevertinti kaip patvirtintų rinkos kainų.'}).encode(),'application/json')
   except Exception:self.send(503,b'{"error":"Paieska laikinai nepasiekiama","prices":[]}','application/json')
  else:self.send(404,b'Not found','text/plain')
if __name__=='__main__':
 from auto_parts_valuation_queue import apply_worker_results
 apply_worker_results()
 ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
,before) or _PREFIX.search(before) or _SUFFIX.search(after):continue
  raw=re.sub(r'[ \u00a0\u202f]','',raw)
  if ',' in raw:raw=raw.replace('.','').replace(',','.')
  elif re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{3})+',raw):raw=raw.replace('.','')
  elif raw.count('.')>1:continue
  try:
   value=Decimal(raw)
   if 1<=value<=10000:values.add(float(value))
  except InvalidOperation:continue
 return values

def lithuanian_listing_url(url):
 try:
  p=urlparse(url)
  return p.scheme=='https' and bool(p.hostname and p.hostname.lower().endswith('.lt')) and not p.username and not p.password and p.port in (None,443) and p.path not in ('','/')
 except (ValueError,TypeError):return False

def listing_key(url):
 try:
  p=urlparse(url);host=p.hostname.lower().removeprefix('www.')
  if host=='rrr.lt':
   m=re.fullmatch(r'/autodalis/([a-z0-9]+)(?:-[^/]+)?/?',p.path,re.I)
   return (host,m.group(1).lower()) if m else None
  if host=='skelbiu.lt':
   m=re.fullmatch(r'/skelbimai/[^/]+-(\d+)\.html/?',p.path,re.I)
   return (host,m.group(1)) if m else None
  from urllib.parse import parse_qsl
  return (host,p.path.rstrip('/'),tuple(sorted((k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid'))))
 except (ValueError,TypeError,AttributeError):return None

def matching_listing(q,title,body,url):
 tokens=[t for t in re.findall(r'[\w-]+',q.casefold()) if len(t)>=3]
 # Numeric OEM codes (including leading zeros) also require an exact primary match.
 # Short numbers such as model years remain descriptive tokens.
 identifiers=[t for t in tokens if (len(t)>=5 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)) or re.fullmatch(r'[0-9]{7,14}',t)]
 searchable=(title+' '+body).casefold()
 primary=(title+' '+urlparse(url).path).casefold()
 if identifiers and not any(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',primary) for t in identifiers):return False
 words=[t for t in tokens if t not in identifiers]
 if not identifiers and words and (sum(t in searchable for t in words)<min(2,len(words)) or not any(t in primary for t in words)):return False
 # When a code and descriptive terms are available, reject unrelated categories sharing the code.
 descriptive=[t for t in words if t.isalpha() and len(t)>=4]
 if identifiers and descriptive and not any(t in primary for t in descriptive):return False
 return True

def accumulate_listing(groups,key,url,title,body):
 # Search engines may return the same listing with stale or incomplete snippets.
 vals=snippet_prices(title) or snippet_prices(body)
 if key not in groups:
  groups[key]={'url':url,'title':title,'values':set()}
 groups[key]['values'].update(vals)
 if not groups[key]['title'] and title:groups[key]['title']=title

def summarize_listings(groups):
 prices=[];candidates=[]
 for item in groups.values():
  vals=item['values'];base=dict(url=item['url'],title=item['title'],verified=False)
  if len(vals)==1:prices.append(dict(base,price=next(iter(vals)),source='search_snippet'))
  elif len(candidates)<40:candidates.append(dict(base,price=None,source='search_candidate',conflicting_prices=len(vals)>1))
 prices.sort(key=lambda x:x['price'])
 return prices,candidates

class Handler(BaseHTTPRequestHandler):
 def send(self,status,data,kind):
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_POST(self):
  if not auto_parts_api.handle(self):self.send(404,b'Not found','text/plain')
 def do_GET(self):
  if auto_parts_api.handle(self):return
  p=urlparse(self.path)
  if p.path=='/':
   with open('auto_parts.html','rb') as f:self.send(200,f.read(),'text/html; charset=utf-8')
  elif p.path=='/auto-parts-workshop.webp':
   with open(os.path.join(os.path.dirname(__file__),'auto-parts-workshop.webp'),'rb') as f:
    self.send(200,f.read(),'image/webp')
  elif p.path=='/prices':
   # Price research is an administrator operation; do not expose costly searches publicly.
   if not auto_parts_api.admin(self):
    self.send(401,b'{"error":"Unauthorized"}','application/json');return
   q=parse_qs(p.query).get('q',[''])[0].strip()[:200]
   if len(q)<3:
    self.send(400,b'{"error":"Search query too short"}','application/json');return
   out=[];candidates=[];groups={}
   # Reject obviously unrelated search hits; snippets remain unverified evidence.
   try:
    if q:
     results=[]; failures=[]
     def lookup(request):
      query,region=request
      try:return DDGS(timeout=8).text(query,region=region,max_results=15)
      except Exception as e:
       failures.append(type(e).__name__);return []
     with ThreadPoolExecutor(max_workers=4) as pool:
      for batch in pool.map(lookup,[(q+' naudota detalė kaina €','lt-lt'),(q+' naudotos autodetalės parduoda €','lt-lt'),(q+' site:rrr.lt','lt-lt'),(q+' site:skelbiu.lt','lt-lt')]):results.extend(batch)
     for x in results:
      url=x.get('href','');title=x.get('title','');body=x.get('body','')
      if not lithuanian_listing_url(url):continue
      key=listing_key(url)
      if key is None or not matching_listing(q,title,body,url):continue
      accumulate_listing(groups,key,url,title,body)
    out,candidates=summarize_listings(groups)
    if q and not results and failures:
     self.send(503,json.dumps({'error':'Paieškos šaltiniai laikinai nepasiekiami','prices':[]}).encode(),'application/json');return
    self.send(200,json.dumps({'prices':out,'candidates':candidates,'verification':'unverified_search_snippets','notice':'Kainos rastos Lietuvos svetainių paieškos ištraukose; originalūs skelbimai nepatikrinti. Nevertinti kaip patvirtintų rinkos kainų.'}).encode(),'application/json')
   except Exception:self.send(503,b'{"error":"Paieska laikinai nepasiekiama","prices":[]}','application/json')
  else:self.send(404,b'Not found','text/plain')
if __name__=='__main__':
 from auto_parts_valuation_queue import apply_worker_results
 apply_worker_results()
 ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
,re.I)
_SUFFIX = re.compile(r'^\s*[-–—]\s*(?:€\s*)?\d',re.I)

def snippet_prices(text):
 values=set()
 for match in _PRICE.finditer(text):
  raw=next(v for v in match.groups() if v is not None)
  if re.search(r'[0-9][ \u00a0\u202f]+$',text[:match.start()]):continue
  raw=re.sub(r'[ \u00a0\u202f]','',raw)
  if ',' in raw:raw=raw.replace('.','').replace(',','.')
  elif re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{3})+',raw):raw=raw.replace('.','')
  elif raw.count('.')>1:continue
  try:
   value=Decimal(raw)
   if 1<=value<=10000:values.add(float(value))
  except InvalidOperation:continue
 return values

def lithuanian_listing_url(url):
 try:
  p=urlparse(url)
  return p.scheme=='https' and bool(p.hostname and p.hostname.lower().endswith('.lt')) and not p.username and not p.password and p.port in (None,443) and p.path not in ('','/')
 except (ValueError,TypeError):return False

def listing_key(url):
 try:
  p=urlparse(url);host=p.hostname.lower().removeprefix('www.')
  if host=='rrr.lt':
   m=re.fullmatch(r'/autodalis/([a-z0-9]+)(?:-[^/]+)?/?',p.path,re.I)
   return (host,m.group(1).lower()) if m else None
  if host=='skelbiu.lt':
   m=re.fullmatch(r'/skelbimai/[^/]+-(\d+)\.html/?',p.path,re.I)
   return (host,m.group(1)) if m else None
  from urllib.parse import parse_qsl
  return (host,p.path.rstrip('/'),tuple(sorted((k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid'))))
 except (ValueError,TypeError,AttributeError):return None

def matching_listing(q,title,body,url):
 tokens=[t for t in re.findall(r'[\w-]+',q.casefold()) if len(t)>=3]
 # Numeric OEM codes (including leading zeros) also require an exact primary match.
 # Short numbers such as model years remain descriptive tokens.
 identifiers=[t for t in tokens if (len(t)>=5 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)) or re.fullmatch(r'[0-9]{7,14}',t)]
 searchable=(title+' '+body).casefold()
 primary=(title+' '+urlparse(url).path).casefold()
 if identifiers and not any(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',primary) for t in identifiers):return False
 words=[t for t in tokens if t not in identifiers]
 if not identifiers and words and (sum(t in searchable for t in words)<min(2,len(words)) or not any(t in primary for t in words)):return False
 # When a code and descriptive terms are available, reject unrelated categories sharing the code.
 descriptive=[t for t in words if t.isalpha() and len(t)>=4]
 if identifiers and descriptive and not any(t in primary for t in descriptive):return False
 return True

def accumulate_listing(groups,key,url,title,body):
 # Search engines may return the same listing with stale or incomplete snippets.
 vals=snippet_prices(title) or snippet_prices(body)
 if key not in groups:
  groups[key]={'url':url,'title':title,'values':set()}
 groups[key]['values'].update(vals)
 if not groups[key]['title'] and title:groups[key]['title']=title

def summarize_listings(groups):
 prices=[];candidates=[]
 for item in groups.values():
  vals=item['values'];base=dict(url=item['url'],title=item['title'],verified=False)
  if len(vals)==1:prices.append(dict(base,price=next(iter(vals)),source='search_snippet'))
  elif len(candidates)<40:candidates.append(dict(base,price=None,source='search_candidate',conflicting_prices=len(vals)>1))
 prices.sort(key=lambda x:x['price'])
 return prices,candidates

class Handler(BaseHTTPRequestHandler):
 def send(self,status,data,kind):
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def do_POST(self):
  if not auto_parts_api.handle(self):self.send(404,b'Not found','text/plain')
 def do_GET(self):
  if auto_parts_api.handle(self):return
  p=urlparse(self.path)
  if p.path=='/':
   with open('auto_parts.html','rb') as f:self.send(200,f.read(),'text/html; charset=utf-8')
  elif p.path=='/auto-parts-workshop.webp':
   with open(os.path.join(os.path.dirname(__file__),'auto-parts-workshop.webp'),'rb') as f:
    self.send(200,f.read(),'image/webp')
  elif p.path=='/prices':
   # Price research is an administrator operation; do not expose costly searches publicly.
   if not auto_parts_api.admin(self):
    self.send(401,b'{"error":"Unauthorized"}','application/json');return
   q=parse_qs(p.query).get('q',[''])[0].strip()[:200]
   if len(q)<3:
    self.send(400,b'{"error":"Search query too short"}','application/json');return
   out=[];candidates=[];groups={}
   # Reject obviously unrelated search hits; snippets remain unverified evidence.
   try:
    if q:
     results=[]; failures=[]
     def lookup(request):
      query,region=request
      try:return DDGS(timeout=8).text(query,region=region,max_results=15)
      except Exception as e:
       failures.append(type(e).__name__);return []
     with ThreadPoolExecutor(max_workers=4) as pool:
      for batch in pool.map(lookup,[(q+' naudota detalė kaina €','lt-lt'),(q+' naudotos autodetalės parduoda €','lt-lt'),(q+' site:rrr.lt','lt-lt'),(q+' site:skelbiu.lt','lt-lt')]):results.extend(batch)
     for x in results:
      url=x.get('href','');title=x.get('title','');body=x.get('body','')
      if not lithuanian_listing_url(url):continue
      key=listing_key(url)
      if key is None or not matching_listing(q,title,body,url):continue
      accumulate_listing(groups,key,url,title,body)
    out,candidates=summarize_listings(groups)
    if q and not results and failures:
     self.send(503,json.dumps({'error':'Paieškos šaltiniai laikinai nepasiekiami','prices':[]}).encode(),'application/json');return
    self.send(200,json.dumps({'prices':out,'candidates':candidates,'verification':'unverified_search_snippets','notice':'Kainos rastos Lietuvos svetainių paieškos ištraukose; originalūs skelbimai nepatikrinti. Nevertinti kaip patvirtintų rinkos kainų.'}).encode(),'application/json')
   except Exception:self.send(503,b'{"error":"Paieska laikinai nepasiekiama","prices":[]}','application/json')
  else:self.send(404,b'Not found','text/plain')
if __name__=='__main__':
 from auto_parts_valuation_queue import apply_worker_results
 apply_worker_results()
 ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
