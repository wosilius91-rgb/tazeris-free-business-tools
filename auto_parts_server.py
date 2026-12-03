import os,json,re,unicodedata
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlparse,parse_qs,unquote
from ddgs import DDGS
import auto_parts_api
from decimal import Decimal, InvalidOperation

# Lithuanian listing amounts: never mistake the tail of 1 200 EUR for 200 EUR.
_NUMBER = r'(?:[0-9]{1,3}(?:[ \u00a0\u202f.][0-9]{3})+|[0-9]+)(?:[,.][0-9]{1,2})?'
_PRICE = re.compile(r'(?<![\w.,])(?:€[ \u00a0\u202f]*('+_NUMBER+r')(?![\w.,])|('+_NUMBER+r')[ \u00a0\u202f]*(?:€|EUR\b))', re.I)

# Ranges, starting prices and shipping fees are not individual item prices.
_PREFIX = re.compile(r'(?:\b(?:nuo|iki|from|starting at|pristatymas|pristatymo kaina|siuntimas|siuntimo kaina|shipping|delivery|paslaugos mokestis|aptarnavimo mokestis|service fee)\s*[:=]?\s*|\d\s*(?:€|EUR)?\s*[-–—]\s*)$',re.I)
_SUFFIX = re.compile(r'^\s*[-–—]\s*(?:€\s*)?\d',re.I)

_RATE_SUFFIX = re.compile(r'^\s*/\s*[^\W\d_]',re.I)
_FEE_SUFFIX = re.compile(r'^\s*(?:pristatymas|siuntimas|shipping|delivery|paslaugos mokestis|aptarnavimo mokestis|service fee)\b',re.I)

def snippet_prices(text):
 values=set()
 for match in _PRICE.finditer(text):
  raw=next(v for v in match.groups() if v is not None)
  before=text[:match.start()];after=text[match.end():]
  if re.search(r'[0-9][ \u00a0\u202f]+$',before) or _PREFIX.search(before) or _SUFFIX.search(after):continue
  if before.endswith(('-', '−')) or _RATE_SUFFIX.match(after):continue
  if before.rstrip().endswith('+') and _FEE_SUFFIX.match(after):continue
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

def search_text(value):
 return ''.join(c for c in unicodedata.normalize('NFKD',value.casefold()) if not unicodedata.combining(c))

_POSITION_PAIRS=(
 (r'\b(?:priekin\w*|front)\b',r'\b(?:galin\w*|rear)\b'),
 (r'\b(?:kair\w*|left)\b',r'\b(?:desin\w*|right)\b'),
 (r'\b(?:virsutin\w*|upper)\b',r'\b(?:apatin\w*|lower)\b'),
)

def matching_position(query,primary):
 # When a position is explicitly requested, reject opposite, missing or
 # ambiguous positions in the listing title and URL. Related parts in
 # the search snippet cannot supply the missing evidence.
 for first,second in _POSITION_PAIRS:
  wanted=(bool(re.search(first,query)),bool(re.search(second,query)))
  if wanted==(False,False) or wanted==(True,True):continue
  found=(bool(re.search(first,primary)),bool(re.search(second,primary)))
  if found!=wanted:return False
 return True

# Require the actual requested part family in the listing title or path.
# Generic brand/position words and related recommendations cannot substitute.
_PART_FAMILIES=(
 r'\b(?:bamper\w*|bufer\w*|bumper\w*)\b',
 r'\b(?:zibint\w*|far[aoeuy]\w*|headlight\w*|taillight\w*|headlamp\w*)\b',
 r'\b(?:veidrod\w*|mirror\w*)\b',
 r'\b(?:sparn\w*|fender\w*)\b',
 r'\b(?:kapot\w*|hood|bonnet)\b',
 r'\b(?:durel\w*|durys|duru|duris|durimis|door\w*)\b',
 r'\b(?:radiator\w*|radiater\w*)\b',
 r'\b(?:generator\w*|alternator\w*)\b',
 r'\b(?:starter\w*)\b',
 r'\b(?:turbina|turbin\w*|turbo\w*)\b',
 r'\b(?:purkstuk\w*|injector\w*)\b',
 r'\b(?:amortizator\w*|shock absorber\w*)\b',
 r'\b(?:ratlank\w*|rim\w*)\b',
 r'\b(?:padang\w*|tyre\w*|tire\w*)\b',
 r'\b(?:katalizator\w*|catalytic converter\w*)\b',
 r'\b(?:akumuliator\w*|battery|batteries)\b',
 r'\b(?:kompresor\w*|compressor\w*)\b',
 r'\b(?:siurbl\w*|pump\w*)\b',
)

def matching_part_family(query,primary):
 # URL slugs may contain underscores; treat those as separators.
 query=query.replace('_',' '); primary=primary.replace('_',' ')
 for pattern in _PART_FAMILIES:
  if re.search(pattern,query) and not re.search(pattern,primary):return False
 return True

def matching_listing(q,title,body,url):
 tokens=re.findall(r'[\w-]+',search_text(q))
 # Short model and generation identifiers (A6, C7, E70, W212, Mk5) must
 # appear in the actual listing, not just in related recommendations.
 model_codes=[t for t in tokens if re.fullmatch(r'(?:[a-z][0-9]{1,3}|mk[0-9]{1,2})',t)]
 tokens=[t for t in tokens if len(t)>=3 and t not in model_codes]
 identifiers=[t for t in tokens if (len(t)>=5 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)) or re.fullmatch(r'[0-9]{7,14}',t)]
 searchable=search_text(title+' '+body)
 primary=search_text(title+' '+unquote(urlparse(url).path))
 if not matching_position(search_text(q),primary):return False
 if not matching_part_family(search_text(q),primary):return False
 def exact(t):return bool(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',primary))
 if any(not exact(t) for t in model_codes):return False
 if identifiers and not any(exact(t) for t in identifiers):return False
 words=[t for t in tokens if t not in identifiers]
 if not identifiers and words and (sum(t in searchable for t in words)<min(2,len(words)) or not any(t in primary for t in words)):return False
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

def price_results(q):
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
   return 503,{'error':'Paieškos šaltiniai laikinai nepasiekiami','prices':[],'candidates':[]}
  return 200,{'prices':out,'candidates':candidates,'verification':'unverified_search_snippets','notice':'Kainos rastos Lietuvos svetainių paieškos ištraukose; originalūs skelbimai nepatikrinti. Nevertinti kaip patvirtintų rinkos kainų.'}
 except Exception:return 503,{'error':'Paieška laikinai nepasiekiama','prices':[],'candidates':[]}

# Wake immediately on a submitted request; recover expired claims after restart.
from threading import Event
_search_wake=Event()
def run_private_search_worker():
 import logging
 from auto_parts_valuation_queue import process_async_search
 while True:
  try:
   if process_async_search(price_results):continue
  except Exception as exc:
   logging.warning("AUTOVALTA private search worker: %s",type(exc).__name__)
  _search_wake.wait(30)
  _search_wake.clear()

class Handler(BaseHTTPRequestHandler):
 def wake_search_worker(self):_search_wake.set()
 def price_results(self,q):return price_results(q)
 def send(self,status,data,kind):
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def send_private_preview(self,status,data):
  self.send_response(status)
  self.send_header('Content-Type','text/html; charset=utf-8')
  self.send_header('Cache-Control','private, no-store')
  self.send_header('X-Robots-Tag','noindex, nofollow, noarchive')
  self.send_header('X-Content-Type-Options','nosniff')
  self.send_header('X-Frame-Options','DENY')
  self.send_header('Referrer-Policy','no-referrer')
  self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self'; connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")
  self.send_header('Content-Length',str(len(data)))
  self.end_headers();self.wfile.write(data)
 def do_POST(self):
  if not auto_parts_api.handle(self):self.send(404,b'Not found','text/plain')
 def do_GET(self):
  if auto_parts_api.handle(self):return
  p=urlparse(self.path)
  if p.path=='/':
   with open('auto_parts.html','rb') as f:self.send(200,f.read(),'text/html; charset=utf-8')
  elif p.path=='/perziura':
   if not auto_parts_api.admin(self):
    self.send_private_preview(401,('<!doctype html><html lang="lt"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>Privati AUTOVALTA peržiūra</title><style>body{background:#0b1421;color:#f6f8fc;font:16px system-ui;max-width:440px;margin:12vh auto;padding:24px}a{display:inline-block;background:#f4bd63;color:#18202a;padding:14px 20px;border-radius:8px;font-weight:700;text-decoration:none}img{width:100%;height:auto}p{line-height:1.55;color:#c3d0df}</style><img src="/autovalta-logo.png" alt="AUTOVALTA"><h1>Privati svetainės peržiūra</h1><p>Šis demonstracinis puslapis skirtas tik administratoriui. Prisijunkite esamoje valdymo sistemoje, tada atidarykite peržiūrą.</p><a href="/">Prisijungti</a></html>').encode('utf-8'))
    return
   with open(os.path.join(os.path.dirname(__file__),'auto_parts_preview.html'),'rb') as f:self.send_private_preview(200,f.read())
  elif p.path=='/autovalta-logo.png':
   with open(os.path.join(os.path.dirname(__file__),'autovalta-logo.png'),'rb') as f:self.send(200,f.read(),'image/png')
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
   status,payload=self.price_results(q)
   self.send(status,json.dumps(payload,ensure_ascii=False).encode(),'application/json')
  else:self.send(404,b'Not found','text/plain')
def deployment_smoke_check(port):
 # Exercise the actual deployed HTTP handler without creating inventory,
 # registering credentials, consuming login attempts or logging secrets.
 import logging
 from urllib.request import Request, urlopen
 from urllib.error import HTTPError
 origin='https://tazeris-auto-parts.onrender.com'
 def request(path, method='GET', request_origin=origin):
  headers={'Origin':request_origin,'Content-Type':'application/json'}
  req=Request(f'http://127.0.0.1:{port}'+path,headers=headers,
              data=b'{}' if method=='POST' else None,method=method)
  try:
   with urlopen(req,timeout=10) as response:
    return response.status,json.loads(response.read())
  except HTTPError as exc:
   return exc.code,None
 checks=(
  ('passkey_options','/api/passkey/login/options','POST',origin,200,
   lambda v:isinstance(v,dict) and isinstance(v.get('token'),str)
       and isinstance(v.get('options'),dict)
       and isinstance(v['options'].get('challenge'),str)
       and v['options'].get('rpId')=='tazeris-auto-parts.onrender.com'
       and v['options'].get('userVerification')=='required'),
  ('anonymous_session','/api/session','GET',origin,200,lambda v:v=={'admin':False}),
  ('anonymous_enrollment','/api/passkey/register/options','POST',origin,401,lambda v:True),
  ('anonymous_upload','/api/upload','POST',origin,401,lambda v:True),
  ('anonymous_reports','/api/report?period=7d','GET',origin,401,lambda v:True),
  ('anonymous_backup','/api/backup','GET',origin,401,lambda v:True),
  ('anonymous_drafts','/api/valuation-requests','GET',origin,401,lambda v:True),
  ('anonymous_preview','/perziura','GET',origin,401,lambda v:True),
  ('anonymous_preview_catalogue','/api/preview/items','GET',origin,401,lambda v:True),
  ('anonymous_draft_edit','/api/valuation-requests/00000000-0000-4000-8000-000000000000/identity','POST',origin,401,lambda v:True),
  ('anonymous_draft_search','/api/valuation-requests/00000000-0000-4000-8000-000000000000/search','POST',origin,401,lambda v:True),
  ('anonymous_draft_reject','/api/valuation-requests/00000000-0000-4000-8000-000000000000/reject','POST',origin,401,lambda v:True),
  ('foreign_origin','/api/passkey/login/options','POST','https://invalid.example',403,lambda v:True),
  ('public_catalogue','/api/items','GET',origin,200,
   lambda v:isinstance(v,dict) and isinstance(v.get('items'),list)
       and all(isinstance(item,dict) and set(item)<=
               {'id','name','description','market','quick','status','sold_at','photo','photos'}
               for item in v['items'])),
 )
 passed=0
 for name,path,method,request_origin,expected,validate in checks:
  try:
   status,payload=request(path,method,request_origin)
   ok=status==expected and validate(payload)
   passed+=int(ok)
   logging.warning('Auto Parts deployment smoke %s: %s (HTTP %s)',
                   name,'PASS' if ok else 'FAIL',status)
  except Exception as exc:
   logging.warning('Auto Parts deployment smoke %s: FAIL (%s)',name,type(exc).__name__)
 logging.warning('Auto Parts deployment smoke summary: %s/%s passed',passed,len(checks))

 # Verify persisted worker results on real HTTP after startup. Do not log descriptions,
 # prices, image contents or credentials. Sold/expired records need not be public.
 try:
  from datetime import datetime,timezone
  from auto_parts_domain import public_visible
  import hashlib
  results=json.loads(os.getenv('AUTO_PARTS_WORKER_RESULTS') or '[]')
  for result in results[:20]:
   if result.get('status')!='completed':continue
   key=result.get('id')
   item=auto_parts_api.load_item(key)
   if item is None:
    from auto_parts_valuation_queue import list_requests
    draft=next((x for x in list_requests() if x['id']==key and x['status']=='ready'),None)
    status,payload=request('/api/items')
    absent=status==200 and isinstance(payload,dict) and not any(x.get('id')==key for x in payload.get('items',[]))
    logging.warning('Auto Parts live draft isolation: %s','PASS' if draft and absent else 'FAIL')
    continue
   if not public_visible(item,datetime.now(timezone.utc)):
    logging.warning('Auto Parts live valuation persistence: PASS (retained non-public item)')
    continue
   status,payload=request('/api/items')
   found=next((x for x in payload.get('items',[]) if x.get('id')==key),None) if status==200 and isinstance(payload,dict) else None
   expected=auto_parts_api.public_item(item)
   if found!=expected or not found.get('description') or not (0<found.get('quick',0)<=found.get('market',0)):
    logging.warning('Auto Parts live valuation persistence: FAIL (public inventory mismatch)')
    continue
   photo=found['photo']
   with urlopen(f'http://127.0.0.1:{port}'+photo,timeout=10) as response:
    raw=response.read(8*1024*1024+1)
    photo_ok=response.status==200 and len(raw)<=8*1024*1024 and hashlib.sha256(raw).hexdigest()==photo.rsplit('/',1)[1]
   logging.warning('Auto Parts live valuation persistence: %s (catalogue, description, prices and original image)', 'PASS' if photo_ok else 'FAIL')
 except Exception as exc:
  logging.warning('Auto Parts live valuation persistence: FAIL (%s)',type(exc).__name__)


if __name__=='__main__':
 from auto_parts_valuation_queue import apply_worker_results
 from threading import Thread
 apply_worker_results()
 server=ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler)
 Thread(target=run_private_search_worker,daemon=True).start()
 if os.getenv('RENDER')=='true':
  Thread(target=deployment_smoke_check,args=(server.server_port,),daemon=True).start()
 server.serve_forever()
