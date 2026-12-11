import os,json,re,unicodedata,logging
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

_RATE_SUFFIX = re.compile(r'^\s*/\s*(?:\d+\s*)?[^\W\d_]',re.I)
_NET_SUFFIX = re.compile(r'^\s*(?:be\s+PVM\b|(?:net|excluding|without)\s+VAT\b)',re.I)
_FINANCE_PREFIX = re.compile(r'(?:\b(?:menesio\s+imoka|pradine\s+imoka|bendra\s+moketina\s+suma|paskolos\s+suma|administravimo\s+mokestis|monthly\s+payment|down\s+payment|loan\s+amount|total\s+payable)\s*[:=\u2013\u2014-]?\s*)$',re.I)
_FEE_SUFFIX = re.compile(r'^\s*(?:pristatymas|siuntimas|shipping|delivery|paslaugos mokestis|aptarnavimo mokestis|service fee)\b',re.I)

def snippet_prices(text):
 values=set()
 for match in _PRICE.finditer(text):
  raw=next(v for v in match.groups() if v is not None)
  before=text[:match.start()];after=text[match.end():]
  if re.search(r'[0-9][ \u00a0\u202f]+$',before) or _PREFIX.search(before) or _SUFFIX.search(after):continue
  if before.endswith(('-', '−')) or _RATE_SUFFIX.match(after) or _NET_SUFFIX.match(after):continue
  if _FINANCE_PREFIX.search(search_text(before)):continue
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

def listing_key(url):
 # Keep search deduplication identical to the administrator evidence validator.
 from auto_parts_domain import comparable_listing_key
 try:return comparable_listing_key(url)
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
 r'\b(?:radij\w*|magnetol\w*|multimedij\w*|radio|head unit)\b',
 r'\b(?:pavaru\s+dez\w*|greiciu\s+dez\w*|gearbox|transmission)\b',
 r'\b(?:sankab\w*|clutch)\b',
 r'\b(?:smagrat\w*|flywheel)\b',
 r'\b(?:saugos\s+pagalv\w*|airbag\w*)\b',
 r'\b(?:valdymo\s+blok\w*|control\s+unit|ecu)\b',
)

def matching_part_family(query,primary):
 # URL slugs may contain underscores; treat those as separators.
 query=query.replace('_',' '); primary=primary.replace('_',' ')
 for pattern in _PART_FAMILIES:
  if re.search(pattern,query) and not re.search(pattern,primary):return False
 return True

# A requested make must be in the actual listing, never only in related
# recommendations. Aliases are deliberately limited to equivalent makes.
_MAKE_ALIASES=(
 ('audi',),('bmw',),('vw','volkswagen'),('mercedes','mercedes benz'),
 ('skoda',),('seat',),('cupra',),('ford',),('opel','vauxhall'),
 ('toyota',),('lexus',),('honda',),('nissan',),('mazda',),
 ('mitsubishi',),('subaru',),('suzuki',),('hyundai',),('kia',),
 ('renault',),('dacia',),('peugeot',),('citroen',),('volvo',),
 ('saab',),('fiat',),('alfa romeo',),('lancia',),('jeep',),
 ('land rover',),('jaguar',),('chevrolet',),('chrysler',),
 ('dodge',),('porsche',),('tesla',),('mini',),('smart',)
)

_NAMED_MODELS=(
 ('golf','passat','polo','tiguan','touran','touareg','sharan','caddy','arteon','bora','jetta'),
 ('octavia','superb','fabia','kodiaq','karoq','scala','rapid','roomster','yeti'),
 ('focus','mondeo','fiesta','kuga','transit','smax','galaxy','ranger','mustang'),
 ('astra','vectra','insignia','corsa','zafira','meriva','mokka','vivaro'),
 ('corolla','avensis','yaris','rav4','prius','auris','hilux','camry'),
 ('megane','laguna','clio','scenic','espace','trafic','master','captur','talisman'),
 ('sandero','logan','duster','lodgy','dokker','jogger'),
 ('civic','accord','jazz','crv','hrv'),
 ('qashqai','xtrail','juke','micra','note','navara'),
 ('sorento','sportage','ceed','picanto','rio'),
 ('tucson','santafe','i30','i20','i40','kona'),
 ('leon','ibiza','alhambra','ateca','arona','toledo'),
)
# Only apply named model terms where the corresponding make is in the query.
_MODEL_MAKES=(('vw','volkswagen'),('skoda',),('ford',),('opel','vauxhall'),
 ('toyota',),('renault',),('dacia',),('honda',),('nissan',),('kia',),
 ('hyundai',),('seat',))

def matching_make(query,primary):
 def normalize(value):return re.sub(r'[^a-z0-9]+',' ',value).strip()
 q,p=normalize(query),normalize(primary)
 def has(text,alias):return (' '+alias+' ') in (' '+text+' ')
 for aliases in _MAKE_ALIASES:
  if any(has(q,a) for a in aliases) and not any(has(p,a) for a in aliases):
   return False
 # BMW numeric model/trim identifiers (320, 530e, 520d) are distinct.
 # Missing suffixes require manual inspection, not an automatic match.
 if has(q,'bmw'):
  for model in re.findall(r'\b[1-8][0-9]{2}(?:d|i|e|xd|xi|gt)?\b',q):
   if not has(p,model):return False
 for aliases,models in zip(_MODEL_MAKES,_NAMED_MODELS):
  if any(has(q,a) for a in aliases):
   for model in models:
    if has(q,model) and not has(p,model):return False
 return True

# Common single-label OEM formats. Match the entire code, including its
# variant suffix, rather than treating the separated groups as search words.
_OEM_SEP=r'[ ._-]*'
_OEM_FORMATS=(
 r'(?:[0-9][a-z][a-z0-9]|[0-9][a-z0-9][a-z])'+_OEM_SEP+r'[0-9]{3}'+_OEM_SEP+r'[0-9]{3}(?:'+_OEM_SEP+r'[a-z]{1,2})?',
 r'0'+_OEM_SEP+r'[0-9]{3}'+_OEM_SEP+r'[0-9]{3}'+_OEM_SEP+r'[0-9]{3}',
 r'[0-9]{2}'+_OEM_SEP+r'[0-9]{2}'+_OEM_SEP+r'[0-9]'+_OEM_SEP+r'[0-9]{3}'+_OEM_SEP+r'[0-9]{3}',
)

def formatted_oem_match(query,title):
 query=search_text(query).strip()
 for pattern in _OEM_FORMATS:
  if re.fullmatch(pattern,query):
   compact=lambda value:re.sub(r'[ ._-]','',value)
   wanted=compact(query)
   # A URL can contain the marketplace's own listing ID. Require the OEM
   # in the actual title for these code-only searches, not a URL or snippet.
   return any(compact(m.group())==wanted for m in re.finditer(r'(?<![a-z0-9])'+pattern+r'(?![a-z0-9])',search_text(title)))
 return None

def compact_oem_labels(value):
 # Normalize known label formats inside a longer descriptive query/title.
 # Do not compact unrelated words or use the listing URL as OEM evidence.
 value=search_text(value)
 for pattern in _OEM_FORMATS:
  value=re.sub(r'(?<![a-z0-9])'+pattern+r'(?![a-z0-9])',
               lambda m:re.sub(r'[ ._-]','',m.group()),value)
 return value

# Some common model generations are written as Golf 5, Golf V or Golf Mk5.
# Do not silently drop a short generation number as a generic search word.
# Require the generation in the actual listing title, not a related snippet,
# and do not confuse a decimal engine size (2.0) with a generation.
_NAMED_GENERATION=re.compile(
 r'\b(golf|focus|mondeo|octavia|fabia|superb|megane|clio|scenic|laguna|espace)'
 r'[\s-]+(?:mk[\s-]*)?(10|[1-9]|viii|vii|iii|vi|iv|ix|ii|x|v|i)'
 r'(?![a-z0-9]|[.,]\d)')
_ROMAN_GENERATIONS={v:i for i,v in enumerate(('i','ii','iii','iv','v','vi','vii','viii','ix','x'),1)}

def named_generations(text):
 result={}
 for model,raw in _NAMED_GENERATION.findall(search_text(text)):
  result.setdefault(model,set()).add(int(raw) if raw.isdigit() else _ROMAN_GENERATIONS[raw])
 return result

def match_named_generation_query(query,title):
 wanted=named_generations(query)
 if not wanted:return query
 found=named_generations(title)
 if any(len(gens)!=1 or found.get(model)!=gens for model,gens in wanted.items()):
  return None
 # The paired generation is now verified as a single equivalent spelling.
 # The remaining model/make/OEM/part checks still run normally.
 return _NAMED_GENERATION.sub(lambda m:m.group(1),query)

# Explicit equipment and component qualifiers must come from the title.
# A model match alone is not enough: a mirror glass is not an entire mirror,
# and a halogen headlamp is not a xenon headlamp. Snippets and URL slugs
# may contain unrelated variants, so do not use them to satisfy these checks.
_MIRROR_FAMILY=re.compile(r'\b(?:veidrod\w*|mirror\w*)\b')
_LAMP_FAMILY=re.compile(r'\b(?:zibint\w*|far[aoeuy]\w*|headlight\w*|taillight\w*|headlamp\w*)\b')
_MIRROR_COMPONENTS=(
 r'\b(?:stikl\w*|glass)\b',
 r'\b(?:dangtel\w*|cover|cap)\b',
 r'\b(?:varikliuk\w*|motor)\b',
)
_LAMP_COMPONENTS=(
 r'\b(?:lemput\w*|bulb)\b',
 r'\b(?:stikl\w*|les\w*|lens|glass)\b',
 r'\b(?:balast\w*|ballast|valdymo\s+blok\w*|control\s+unit)\b',
)
_LAMP_TECHNOLOGY=(
 r'\b(?:led)\b',
 r'\b(?:ksenon\w*|xenon\w*)\b',
 r'\b(?:halogen\w*)\b',
)
_MIRROR_EQUIPMENT=(
 r'\b(?:sildom\w*|sildym\w*|heated)\b',
 r'\b(?:aklos\w*\s+zon\w*|blind[\s-]+spot)\b',
)

# Negated, missing or broken equipment is not equivalent to functional
# equipment. Keep these listings out of automatic comparisons, including
# explicit negative queries; the administrator can review them manually.
_EQUIPMENT_NEGATION_PREFIX=r'\b(?:be|neturi|nera|without|no|not|non)[\s-]+'
_EQUIPMENT_NEGATION_SUFFIX=r'[\s,:-]+(?:nera|neveik\w*|suged\w*|missing|not[\s-]+working|broken|inoperative)\b'
def ambiguous_equipment(value,equipment):
 for pattern in equipment:
  if re.search(_EQUIPMENT_NEGATION_PREFIX+pattern,value):return True
  if re.search(pattern+_EQUIPMENT_NEGATION_SUFFIX,value):return True
 # Lithuanian attaches the negative prefix to the adjective.
 if equipment is _MIRROR_EQUIPMENT and re.search(r'\b(?:nesildom\w*|nesildym\w*|unheated)\b',value):return True
 return False

def matching_equipment(query,title):
 query=search_text(query)
 title=search_text(title)
 def flags(patterns,value):
  return {i for i,pattern in enumerate(patterns) if re.search(pattern,value)}
 for family,components,equipment in (
  (_MIRROR_FAMILY,_MIRROR_COMPONENTS,_MIRROR_EQUIPMENT),
  (_LAMP_FAMILY,_LAMP_COMPONENTS,_LAMP_TECHNOLOGY),
 ):
  if not family.search(query):continue
  if ambiguous_equipment(query,equipment) or ambiguous_equipment(title,equipment):return False
  # Different subcomponents, or an unspecified assembly versus a named
  # subcomponent, are not comparable without manual review.
  if flags(components,query)!=flags(components,title):return False
  requested=flags(equipment,query)
  found=flags(equipment,title)
  if requested and not requested.issubset(found):return False
  # Mixed lighting technologies are ambiguous when one specific type
  # is requested. Do not treat LED/halogen/xenon mixtures as exact matches.
  if family is _LAMP_FAMILY and requested and found!=requested:return False
 return True

# An exact OEM identifies a part, not its condition or availability.
# Reject clear damaged/sold listings before any early identifier match.
# Do not infer condition from related search snippets or URL slugs.
_UNSUITABLE_CONDITION=re.compile(
 r'\b(?:parduota|parduotas|parduoti\s+negalima|isparduota|is?parduotas|'
 r'nebera\s+sandelyje|nebeturim\w*|neparduodam\w*|sold(?:\s+out)?|out\s+of\s+stock|not\s+available|'
 r'su\s+defekt\w*|defektuot\w*|suged\w*|suluz\w*|'
 r'itruk\w*|neveik\w*|remontuotina\w*|'
 r'not\s+working|for\s+spares|spares\s+or\s+repair|'
 r'broken|damaged|cracked|faulty)\b')

def unsuitable_comparison(value):
 value=search_text(value)
 if _UNSUITABLE_CONDITION.search(value):return True
 # An OEM-only query must not bypass equipment-specific condition checks.
 return ((_MIRROR_FAMILY.search(value) and ambiguous_equipment(value,_MIRROR_EQUIPMENT))
         or (_LAMP_FAMILY.search(value) and ambiguous_equipment(value,_LAMP_TECHNOLOGY)))

def matching_listing(q,title,body,url):
 if unsuitable_comparison(q) or unsuitable_comparison(title):return False
 formatted=formatted_oem_match(q,title)
 if formatted is not None:return formatted
 q=compact_oem_labels(q)
 q=match_named_generation_query(q,title)
 if q is None:return False
 title_normalized=compact_oem_labels(title)
 # A short number alone may be a price, year or listing ID rather than an OEM.
 # Standalone mixed codes must occur as complete tokens in the listing title.
 # The path and related snippets are not sufficient identity evidence.
 single=q.strip()
 if re.fullmatch(r'[a-z0-9]+',single) and any(c.isdigit() for c in single):
  if len(single)<4 or (single.isdigit() and len(single)<7):return False
  return bool(re.search(r'(?<![a-z0-9])'+re.escape(single)+r'(?![a-z0-9])',title_normalized))
 tokens=re.findall(r'[\w-]+',q.replace('mercedes-benz','mercedes'))
 # Short model and generation identifiers (A6, C7, E70, W212, Mk5) must
 # appear in the actual listing, not just in related recommendations.
 model_codes=[t for t in tokens if re.fullmatch(r'(?:[a-z][0-9]{1,3}|mk[0-9]{1,2})',t)]
 tokens=[t for t in tokens if len(t)>=3 and t not in model_codes]
 if not tokens and not model_codes:return False
 identifiers=[t for t in tokens if (len(t)>=5 and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)) or re.fullmatch(r'[0-9]{7,14}',t)]
 primary=search_text(title+' '+unquote(urlparse(url).path))
 if not matching_make(search_text(q),primary):return False
 if not matching_position(search_text(q),primary):return False
 if not matching_part_family(search_text(q),primary):return False
 if not matching_equipment(q,title):return False
 def exact(t):return bool(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',primary))
 if any(not exact(t) for t in model_codes):return False
 if identifiers and not all(re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',title_normalized) for t in identifiers):return False
 words=[t for t in tokens if t not in identifiers]
 # Require descriptive matches in the primary title/path; a related item in
 # the snippet must not establish the listing's identity.
 if not identifiers and words and sum(t in primary or (t=='volkswagen' and re.search(r'\bvw\b',primary)) for t in words)<min(2,len(words)):return False
 descriptive=[t for t in words if t.isalpha() and len(t)>=4]
 if identifiers and descriptive and not any(t in primary for t in descriptive):return False
 return True

def accumulate_listing(groups,key,url,title,body):
 # Search engines may return the same listing with stale or incomplete snippets.
 # The body can quote a related product, shipping, or a recommendation.
 # Keep body-only amounts as ambiguity evidence, never as a prefilled price.
 title_vals=snippet_prices(title)
 vals=title_vals or snippet_prices(body)
 if key not in groups:
  groups[key]={'url':url,'title':title,'values':set(),'title_values':set()}
 groups[key]['values'].update(vals)
 groups[key]['title_values'].update(title_vals)
 if not groups[key]['title'] and title:groups[key]['title']=title

def summarize_listings(groups):
 prices=[];candidates=[]
 for item in groups.values():
  vals=item['values'];base=dict(url=item['url'],title=item['title'],verified=False)
  if len(vals)==1 and item['title_values']==vals:
   prices.append(dict(base,price=next(iter(vals)),currency='EUR',source='search_snippet'))
  elif len(candidates)<40:candidates.append(dict(base,price=None,source='search_candidate',conflicting_prices=len(vals)>1))
 prices.sort(key=lambda x:x['price'])
 return prices,candidates

def global_search_query(q):
 # Translate only known generic part/position words. Brand, model, and OEM
 # identifiers are preserved; foreign titles still have to match those.
 value=search_text(q)
 translations=(
  (r'\bvaldymo\s+pult\w*\b','control head'),
  (r'\bvaldymo\s+blok\w*\b','control unit'),
  (r'\b(?:radij\w*|magnetol\w*|racij\w*|stotel\w*)\b','radio'),
  (r'\b(?:zibint\w*|far[aoeuy]\w*|lemp\w*)\b','headlight'),
  (r'\b(?:zarn\w*|slang\w*)\b','hose'),
  (r'\b(?:bamper\w*|bufer\w*)\b','bumper'),
  (r'\bveidrod\w*\b','mirror'), (r'\bkapot\w*\b','hood'),
  (r'\bsparn\w*\b','fender'), (r'\bpurkstuk\w*\b','injector'),
  (r'\bamortizator\w*\b','shock absorber'), (r'\bratlank\w*\b','rim'),
  (r'\bpadang\w*\b','tyre'), (r'\bsiurbl\w*\b','pump'),
  (r'\bpriekin\w*\b','front'), (r'\bgalin\w*\b','rear'),
  (r'\bkair\w*\b','left'), (r'\bdesin\w*\b','right'),
  (r'\bvirsutin\w*\b','upper'), (r'\bapatin\w*\b','lower'),
  (r'\bnaudot\w*\b','used'), (r'\bnauj\w*\b','new'),
 )
 for pattern,replacement in translations:value=re.sub(pattern,replacement,value)
 return value

def price_results(q, *, permission=None):
 out=[];candidates=[];groups={};unsuitable_keys=set()
 def allowed():
  return permission is None or permission() is True
 def cancelled():
  return 409,{'error':'Juodraštis pakeistas. Ieškokite iš naujo.','prices':[],'candidates':[]}
 # Reject obviously unrelated search hits; snippets remain unverified evidence.
 try:
  if not allowed():return cancelled()
  if q:
   from auto_parts_domain import safe_source_url
   from auto_parts_market import lithuanian_offer_url
   global_query=global_search_query(q)
   results=[]; failures=[]
   def lookup(request):
    query,region=request
    # Executor tasks may start after their private draft has been cancelled.
    # Check before constructing the client and immediately before dispatch.
    if not allowed():return None
    try:
     client=DDGS(timeout=8)
    except Exception as e:
     failures.append(type(e).__name__);return []
    if not allowed():return None
    try:return client.text(query,region=region,max_results=15)
    except Exception as e:
     failures.append(type(e).__name__);return []
   with ThreadPoolExecutor(max_workers=4) as pool:
    requests=[(q+' kaina naudotas site:.lt','lt-lt'),
              (global_query+' used price site:.lt','lt-lt'),
              (q+' parduodama site:.lt','lt-lt')]
    batches=list(pool.map(lookup,requests))
   if any(batch is None for batch in batches) or not allowed():return cancelled()
   for batch in batches:results.extend(batch)
   for x in results:
    url=x.get('href','');title=x.get('title','');body=x.get('body','')
    try:url=safe_source_url(url)
    except (ValueError,TypeError):continue
    if not lithuanian_offer_url(url):continue
    key=listing_key(url)
    if key is None:continue
    # Conflicting titles for a canonical listing may represent stale results.
    # A sold/damaged title must veto an older apparently available price,
    # regardless of which search response arrived first. Never infer that
    # condition from unrelated recommendations in the snippet body.
    if unsuitable_comparison(title):
     unsuitable_keys.add(key);continue
    if not matching_listing(q,title,body,url) and not matching_listing(global_query,title,body,url):continue
    accumulate_listing(groups,key,url,title,body)
  for key in unsuitable_keys:groups.pop(key,None)
  out,candidates=summarize_listings(groups)
  if not allowed():return cancelled()
  if q and not results and failures:
   # Class names are sufficient to diagnose provider compatibility without
   # recording the owner's query, returned page content or network URLs.
   logging.warning('AUTOVALTA price search unavailable: %s',','.join(sorted(set(failures))))
   return 503,{'error':'Paieškos šaltiniai laikinai nepasiekiami','prices':[],'candidates':[]}
  return 200,{'prices':out,'candidates':candidates,'verification':'unverified_search_snippets','notice':'Pasiūlymai rasti Lietuvos rinkai skirtų .lt svetainių paieškos ištraukose; originalūs skelbimai ir pardavėjo vieta nepatikrinti. Rodomos tik ištraukose aiškiai EUR nurodytos sumos, kitų valiutų kainos neperskaičiuojamos. Tai nėra patvirtintos rinkos kainos.'}
 except Exception as exc:
  logging.warning('AUTOVALTA price search processing failed: %s',type(exc).__name__)
  return 503,{'error':'Paieška laikinai nepasiekiama','prices':[],'candidates':[]}

# Independent bounded workers: a slow AI provider must not delay an
# administrator's explicit model/OEM search (and vice versa).
from threading import Event
_search_wake=Event()
_recognition_wake=Event()

def wake_private_workers():
 _search_wake.set()
 _recognition_wake.set()

def _run_private_queue(process,lookup,wake,stop_event=None):
 while stop_event is None or not stop_event.is_set():
  # Clear before claiming work so an upload during lookup is not lost.
  wake.clear()
  worked=False
  try:
   worked=process(lookup)
  except Exception as exc:
   logging.warning("AUTOVALTA private search worker: %s",type(exc).__name__)
  if not worked and (stop_event is None or not stop_event.is_set()):
   # Also retry due leases without a new upload.
   wake.wait(5)

def run_private_search_worker(stop_event=None):
 from auto_parts_valuation_queue import process_async_search
 _run_private_queue(process_async_search,price_results,_search_wake,stop_event)

def run_private_recognition_worker(stop_event=None):
 from auto_parts_valuation_queue import process_recognition
 from auto_parts_recognition import recognise
 _run_private_queue(process_recognition,recognise,_recognition_wake,stop_event)

class Handler(BaseHTTPRequestHandler):
 def log_message(self,format,*args):
  # The standard request line includes customer search terms and contact data.
  # Application errors and deployment checks already have redacted log messages.
  return
 def log_request(self,code='-',size='-'):
  import logging
  logging.info('AUTOVALTA HTTP method=%s status=%s',self.command,code)
 def wake_search_worker(self):wake_private_workers()
 def price_results(self,q,*,permission=None):return price_results(q,permission=permission)
 def send(self,status,data,kind):
  self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
 def send_private_preview(self,status,data,public=False):
  self.send_response(status)
  self.send_header('Content-Type','text/html; charset=utf-8')
  self.send_header('Cache-Control','no-store' if public else 'private, no-store')
  self.send_header('X-Robots-Tag','index, follow' if public else 'noindex, nofollow, noarchive')
  self.send_header('X-Content-Type-Options','nosniff')
  self.send_header('X-Frame-Options','DENY')
  self.send_header('Referrer-Policy','no-referrer')
  self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")
  self.send_header('Content-Length',str(len(data)))
  self.end_headers();self.wfile.write(data)
 def do_POST(self):
  if not auto_parts_api.handle(self):self.send(404,b'Not found','text/plain')
 def do_GET(self):
  if auto_parts_api.handle(self):return
  p=urlparse(self.path)
  import auto_parts_website as website
  if p.path=='/health':
   try:
    with auto_parts_api.store.connection() as conn:conn.execute('SELECT 1').fetchone()
    self.send(200,b'{"status":"ok"}','application/json')
   except Exception:self.send(503,b'{"status":"unavailable"}','application/json')
  elif p.path in ('/valdymas','/valdymas/') or (p.path=='/' and not website.public_enabled()):
   with open(os.path.join(os.path.dirname(__file__),'auto_parts.html'),'rb') as f:self.send_private_preview(200,f.read())
  elif p.path in ('/','/perziura','/svetaine','/svetaine/','/svetaine/supirkimas','/svetaine/transportavimas','/svetaine/dalys','/svetaine/kontaktai','/svetaine/privatumas'):
   is_public=website.public_enabled()
   permitted=is_public or auto_parts_api.admin(self)
   template='auto_parts_preview.html' if permitted else 'auto_parts_preview_login.html'
   with open(os.path.join(os.path.dirname(__file__),template),'rb') as f:data=f.read()
   status=200 if permitted else 401
   indexable=is_public
   if is_public:
    import auto_parts_metadata as metadata
    status,data,indexable=metadata.render_public_page(data,p.path,p.query)
   self.send_private_preview(status,data,public=indexable)
  elif p.path=='/robots.txt':
   import auto_parts_metadata as metadata
   text=metadata.robots()
   self.send(200,text.encode(),'text/plain; charset=utf-8')
  elif p.path=='/sitemap.xml':
   import auto_parts_metadata as metadata
   status,data=metadata.sitemap()
   self.send(status,data,'application/xml; charset=utf-8' if status==200 else 'text/plain; charset=utf-8')
  elif p.path in ('/auto_parts_notifications.js','/auto_parts_notifications_sw.js'):
   with open(os.path.join(os.path.dirname(__file__),p.path[1:]),'rb') as f:
    self.send(200,f.read(),'application/javascript; charset=utf-8')
  elif p.path=='/autovalta-logo.png':
   with open(os.path.join(os.path.dirname(__file__),'autovalta-logo.png'),'rb') as f:self.send(200,f.read(),'image/png')
  elif p.path=='/autovalta-logo.webp':
   from auto_parts_image_delivery import logo_response
   try:
    mime,data=logo_response(p.query)
   except ValueError:
    self.send(400,b'Invalid image width','text/plain; charset=utf-8');return
   except OSError:
    self.send(503,b'Image temporarily unavailable','text/plain; charset=utf-8');return
   self.send(200,data,mime)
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
 from auto_parts_origin import public_origin, rp_id
 import auto_parts_website as website
 origin=public_origin()
 public=website.public_enabled()
 def request(path, method='GET', request_origin=origin):
  headers={'Origin':request_origin,'Content-Type':'application/json'}
  req=Request(f'http://127.0.0.1:{port}'+path,headers=headers,
              data=b'{}' if method=='POST' else None,method=method)
  try:
   with urlopen(req,timeout=10) as response:
    raw=response.read()
    return response.status,json.loads(raw) if response.headers.get('Content-Type','').startswith('application/json') else raw
  except HTTPError as exc:
   return exc.code,None
 checks=(
  ('passkey_options','/api/passkey/login/options','POST',origin,200,
   lambda v:isinstance(v,dict) and isinstance(v.get('token'),str)
       and isinstance(v.get('options'),dict)
       and isinstance(v['options'].get('challenge'),str)
       and v['options'].get('rpId')==rp_id()
       and v['options'].get('userVerification')=='required'),
  ('anonymous_session','/api/session','GET',origin,200,lambda v:v=={'admin':False}),
  ('anonymous_enrollment','/api/passkey/register/options','POST',origin,401,lambda v:True),
  ('anonymous_upload','/api/upload','POST',origin,401,lambda v:True),
  ('anonymous_reports','/api/report?period=7d','GET',origin,401,lambda v:True),
  ('anonymous_finance','/api/finance','GET',origin,401,lambda v:True),
  ('anonymous_finance_write','/api/finance','POST',origin,401,lambda v:True),
  ('anonymous_sale_correction','/api/items/00000000-0000-4000-8000-000000000000/sale-correction','POST',origin,401,lambda v:True),
  ('anonymous_sale_history','/api/items/00000000-0000-4000-8000-000000000000/sale-history','GET',origin,401,lambda v:True),
  ('anonymous_backup','/api/backup','GET',origin,401,lambda v:True),
  ('anonymous_drafts','/api/valuation-requests','GET',origin,401,lambda v:True),
  ('anonymous_preview','/perziura','GET',origin,200 if public else 401,lambda v:True),
  ('anonymous_website','/svetaine','GET',origin,200 if public else 401,lambda v:True),
  ('anonymous_website_catalogue','/svetaine/dalys','GET',origin,200 if public else 401,lambda v:True),
  ('anonymous_preview_catalogue','/api/preview/items','GET',origin,401,lambda v:True),
  ('anonymous_preview_config','/api/preview/config','GET',origin,401,lambda v:True),
  ('anonymous_draft_edit','/api/valuation-requests/00000000-0000-4000-8000-000000000000/identity','POST',origin,401,lambda v:True),
  ('anonymous_draft_search','/api/valuation-requests/00000000-0000-4000-8000-000000000000/search','POST',origin,401,lambda v:True),
  ('anonymous_draft_reject','/api/valuation-requests/00000000-0000-4000-8000-000000000000/reject','POST',origin,401,lambda v:True),
  ('foreign_origin','/api/passkey/login/options','POST','https://invalid.example',403,lambda v:True),
  ('private_stock','/api/items','GET',origin,200,lambda v:v=={'items':[]}),
  ('anonymous_settings','/api/settings','GET',origin,401,lambda v:True),
  ('anonymous_settings_write','/api/settings','POST',origin,401,lambda v:True),
  ('private_advertising_plan','/api/advertising/plan','GET',origin,401,lambda v:True),
  ('private_recognition_config','/api/recognition/config','GET',origin,401,lambda v:True),
  ('private_recognition_connect','/api/recognition/config','POST',origin,401,lambda v:True),
  ('private_notification_settings','/api/notifications/config','GET',origin,401,lambda v:True),
  ('private_notification_enrollment','/api/notifications/subscribe','POST',origin,401,lambda v:True),
  ('notification_foreign_origin','/api/notifications/subscribe','POST','https://invalid.example',403,lambda v:True),
  ('private_radar_state','/api/radar/state','GET',origin,401,lambda v:True),
  ('private_radar_items','/api/radar/items','GET',origin,401,lambda v:True),
  ('private_radar_settings','/api/radar/settings','POST',origin,401,lambda v:True),
  ('private_radar_groups','/api/radar/groups','POST',origin,401,lambda v:True),
  ('private_radar_manual','/api/radar/manual','POST',origin,401,lambda v:True),
  ('radar_manual_foreign_origin','/api/radar/manual','POST','https://invalid.example',403,lambda v:True),
  ('radar_foreign_origin','/api/radar/monitoring','POST','https://invalid.example',403,lambda v:True),
  ('notification_client_asset','/auto_parts_notifications.js','GET',origin,200,
   lambda v:isinstance(v,bytes) and b'notificationSettings' in v),
  ('notification_worker_asset','/auto_parts_notifications_sw.js','GET',origin,200,
   lambda v:isinstance(v,bytes) and b'notificationclick' in v),
  ('responsive_logo','/autovalta-logo.webp?w=520','GET',origin,200,
   lambda v:isinstance(v,bytes) and v[:4]==b'RIFF' and v[8:12]==b'WEBP'),
  ('anonymous_image','/api/image/'+'0'*64,'GET',origin,404,lambda v:True),
  ('anonymous_image_preview','/api/image/'+'0'*64+'?w=480','GET',origin,404,lambda v:True),
  ('website_config','/api/website/config','GET',origin,200 if public else 401,lambda v:True),
  ('website_items','/api/website/items','GET',origin,200 if public else 401,lambda v:True),
  ('website_catalogue_page','/api/website/items?kind=all&sort=default','GET',origin,200 if public else 401,
   lambda v:not public or isinstance(v,dict) and isinstance(v.get('items'),list) and len(v['items'])<=24 and isinstance(v.get('has_more'),bool)),
  ('website_product_access','/api/website/items/00000000-0000-4000-8000-000000000000','GET',origin,404 if public else 401,lambda v:True),
  ('private_inquiries','/api/inquiries','GET',origin,401,lambda v:True),
  ('private_inquiry_erasure','/api/inquiries/00000000-0000-4000-8000-000000000000/erase','GET',origin,401,lambda v:True),
  ('private_inquiry_write','/api/website/inquiries','POST','https://invalid.example',403,lambda v:True),
  ('database_health','/health','GET',origin,200,lambda v:v=={'status':'ok'}),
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

 # Report only the local provider-configuration state to the authorized host
 # operator; never expose it via the public health endpoint or make an AI call.
 from auto_parts_recognition import log_configuration_readiness
 log_configuration_readiness()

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
   status,payload=request('/api/items')
   hidden=status==200 and payload=={'items':[]}
   photo=item.get('photo','')
   photo_status,_=request(photo) if re.fullmatch(r'/api/image/[0-9a-f]{64}',photo) else (0,None)
   original=auto_parts_api.store.get_image(photo.rsplit('/',1)[1]) if photo else None
   intact=bool(original and hashlib.sha256(original[1]).hexdigest()==photo.rsplit('/',1)[1])
   logging.warning('Auto Parts live valuation persistence: %s (private catalogue and original image)', 'PASS' if hidden and photo_status==404 and intact else 'FAIL')
 except Exception as exc:
  logging.warning('Auto Parts live valuation persistence: FAIL (%s)',type(exc).__name__)


if __name__=='__main__':
 from auto_parts_valuation_queue import apply_worker_results
 from auto_parts_notifications import run_worker as run_notifications_worker
 from threading import Thread
 # Prepare durable core tables without deleting or replacing existing records.
 auto_parts_api.store.initialize()
 # Apply only an explicitly configured, one-time private contact update.
 from auto_parts_settings import import_confirmed_phone, verify_confirmed_phone
 try:
  contact_import=import_confirmed_phone()
  if contact_import in ('applied','already_applied'):
   logging.warning('AUTOVALTA confirmed contact persistence: %s (%s; private projection)',
                   'PASS' if verify_confirmed_phone() else 'FAIL',contact_import)
  elif contact_import!='not_configured':
   logging.warning('AUTOVALTA confirmed contact import: %s',contact_import)
 except Exception as exc:
  logging.warning('AUTOVALTA confirmed contact import: FAIL (%s)',type(exc).__name__)
 from auto_parts_settings import import_confirmed_email, verify_confirmed_email
 try:
  email_import=import_confirmed_email()
  if email_import in ('applied','already_applied'):
   logging.warning('AUTOVALTA confirmed email persistence: %s (%s; private projection)',
                   'PASS' if verify_confirmed_email() else 'FAIL',email_import)
  elif email_import!='not_configured':
   logging.warning('AUTOVALTA confirmed email import: %s',email_import)
 except Exception as exc:
  logging.warning('AUTOVALTA confirmed email import: FAIL (%s)',type(exc).__name__)
 apply_worker_results()
 server=ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler)
 Thread(target=run_private_search_worker,daemon=True).start()
 Thread(target=run_private_recognition_worker,daemon=True).start()
 Thread(target=run_notifications_worker,daemon=True).start()
 if os.getenv('RENDER')=='true':
  Thread(target=deployment_smoke_check,args=(server.server_port,),daemon=True).start()
 server.serve_forever()
