"""Owner workspace browser checks against local fixtures, never a live account."""
import base64
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from auto_parts_advertising import plan as advertising_plan
from auto_parts_settings import DEFAULTS

ROOT = pathlib.Path(__file__).resolve().parent
CHROME = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
NODE = shutil.which('node')
CLIENTS = [
    {'id': 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'reference': 'AV-TEST-1001', 'service': 'buy', 'mode': 'private', 'status': 'new', 'revision': 3, 'photos': ['/api/image/'+'a'*64, '/api/image/'+'b'*64, 'https://invalid.example/photo.jpg'], 'name': 'Testinis Jonas', 'phone': '+37060000002', 'email': 'jonas@example.test', 'vehicle': 'Audi A4', 'place': 'Klaipėda', 'notes': 'Testinė pastaba <img src=x onerror=alert(1)>', 'created_at': '2026-12-04T12:00:00+00:00'},
    {'id': 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', 'reference': 'AV-TEST-1002', 'service': 'transport', 'mode': 'public', 'status': 'contacted', 'revision': 7, 'name': 'Testinė Rasa', 'phone': '+37060000003', 'email': '', 'vehicle': 'BMW 320', 'place': 'Klaipėda → Švėkšna', 'notes': 'Ilga žyma: ' + 'X' * 100, 'created_at': '2026-12-04T13:00:00+00:00'},
]

ADVERTISING = advertising_plan(dict(DEFAULTS, phone="+37060000001", territory="Klaipėda ir Švėkšna"),
                               datetime(2026, 12, 6, tzinfo=timezone.utc))

MOCK = r'''<script>
window.__errors=[];window.__unexpected=[];window.__queries=[];window.__clientWrites=[];window.__settingsWrites=[];
window.__session=true;window.__clients=CLIENTS;window.__stock=[];window.__deferWrite=false;window.__resolveWrite=null;window.__failWrite=false;
window.__deferRead=false;window.__resolveRead=null;window.__adReads=0;window.__deferAdRead=false;window.__resolveAdRead=null;
window.__settings={name:'AUTOVALTA',phone:'+37060000001',email:'kontaktas@example.test',operator_name:'Testinis vykdytojas',territory:'Klaipėda ir Švėkšna',transport_details:'Testinis tralas',pickup_details:'Tik testinis atsiėmimas.',purchase_budget_cents:100000,services:{buy:true,transport:false,parts:true},revision:4,public_launch:false};
window.addEventListener('error',e=>{if(e.message)window.__errors.push(e.message)});
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
window.fetch=async (url,options={})=>{
 const method=options.method||'GET',path=new URL(url,location.origin),data=options.body?JSON.parse(options.body):null;
 const response=(value,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
 if(path.pathname==='/api/session'&&method==='GET')return response({admin:window.__session});
 if(path.pathname==='/api/logout'&&method==='POST'){window.__session=false;return response({ok:true})}
 if(path.pathname==='/api/items'&&method==='GET')return response({items:window.__session?window.__stock:[]});
 if(path.pathname==='/api/valuation-requests'&&method==='GET')return response({requests:[]});
 if(path.pathname==='/api/recognition/config'&&method==='GET')return response({configured:false,managed_by_host:false,attempts_today:0,daily_attempt_limit:60});
 if(path.pathname==='/api/notifications/config'&&method==='GET')return response({public_key:'synthetic-fixture-key',active_devices:0,max_devices:5,pending:0,failed:0,last_sent_at:null});
 if(path.pathname==='/api/radar/state'&&method==='GET')return response({connection:'disconnected',monitoring:false,can_enable:false,notifications_active:false,max_groups:500,revision:1,settings:{include:[],exclude:[],locations:[],min_price:null,max_price:null,unknown_price:'include',unknown_location:'include',notifications:false},groups:[],counts:{all:0,new:0,seen:0,contacted:0,dismissed:0},last_checked_at:null});
 if(path.pathname==='/api/radar/items'&&method==='GET')return response({items:[],total:0,has_more:false,next_cursor:null});
 if(path.pathname==='/api/advertising/plan'&&method==='GET'){
  window.__adReads++;
  if(!window.__session)return response({error:'Unauthorized'},401);
  const plan=JSON.parse(JSON.stringify(ADVERTISING_FIXTURE));
  if(window.__settings.advertising_plan?.buy===false){plan.services.buy.enabled=false;plan.services.buy.drafts=[];plan.services.buy.notice='Privatus planavimas išjungtas.'}
  if(window.__deferAdRead){window.__deferAdRead=false;await new Promise(resolve=>window.__resolveAdRead=resolve)}
  return response(plan);
 }
 if(path.pathname==='/api/settings'&&method==='GET')return response(window.__settings);
 if(path.pathname==='/api/settings'&&method==='POST'){
  window.__settingsWrites.push(data);
  if(data.revision!==window.__settings.revision)return response({error:'Nustatymai pasikeitė.'},409);
  window.__settings={...window.__settings,...data,purchase_budget_cents:Math.round(Number(data.purchase_budget)*100),revision:window.__settings.revision+1};
  return response(window.__settings);
 }
 if(path.pathname==='/api/website/readiness'&&method==='GET')return response({public_enabled:false,ready:true,checks:[{label:'Patvarus duomenų saugojimas',ready:true},{label:'Tikri kontaktai',ready:true},{label:'Viešas paleidimas dar neįjungtas',ready:false}],content_checks:[{key:'pickup_details',label:'Dalių atsiėmimo tvarka',ready:true},{key:'delivery_details',label:'Dalių pristatymo galimybės',ready:false}]});
 if(path.pathname==='/api/inquiries'&&method==='GET'){
  window.__queries.push(url);
  let rows=window.__clients.filter(item=>(!path.searchParams.get('status')||item.status===path.searchParams.get('status'))&&(!path.searchParams.get('service')||item.service===path.searchParams.get('service')));
  const query=(path.searchParams.get('q')||'').toLocaleLowerCase('lt');
  if(query)rows=rows.filter(item=>[item.name,item.phone,item.vehicle,item.reference].some(value=>value.toLocaleLowerCase('lt').includes(query)));
  const result={inquiries:JSON.parse(JSON.stringify(rows)),has_more:false,next_offset:null};
  if(window.__deferRead){window.__deferRead=false;await new Promise(resolve=>window.__resolveRead=resolve)}
  return response(result);
 }
 if(/^\/api\/inquiries\/[a-f0-9-]{36}$/.test(path.pathname)&&method==='POST'){
  const id=path.pathname.split('/').pop();window.__clientWrites.push({id,...data});
  if(window.__deferWrite){window.__deferWrite=false;await new Promise(resolve=>window.__resolveWrite=resolve)}
  if(window.__failWrite){window.__failWrite=false;return response({error:'Užklausa pakeista kitame lange. Atnaujinkite sąrašą.'},409)}
  const item=window.__clients.find(x=>x.id===id);
  if(!item||item.revision!==data.revision)return response({error:'Netinkama užklausos versija.'},409);
  item.status=data.status;item.revision++;return response({ok:true,inquiry:item});
 }
 if(path.pathname==='/api/finance'&&method==='GET')return response({start:'2026-11-04',end:'2026-12-04',income_cents:0,expenses_cents:0,cashflow_cents:0,sold_known_margin_cents:0,sold_count:0,missing_sold_cost_count:0,stock_recorded_cost_cents:0,missing_stock_cost_count:0,entries:[]});
 window.__unexpected.push(method+' '+url);throw Error('Unexpected request '+method+' '+url);
};
window.addEventListener('load',()=>{
 const view=new URLSearchParams(location.search).get('view');
 if(view){let tries=0;const timer=setInterval(()=>{const admin=document.getElementById('sharedAdmin');if(admin&&!admin.hidden){clearInterval(timer);document.querySelector('[data-admin-page="'+view+'"]').click()}else if(++tries>100)clearInterval(timer)},30)}
});
</script>'''.replace('CLIENTS', json.dumps(CLIENTS, ensure_ascii=False)).replace('ADVERTISING_FIXTURE', json.dumps(ADVERTISING, ensure_ascii=False))

PARENT = r'''<!doctype html><meta charset="utf-8"><title>AUTOVALTA isolated owner workspace test</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1100px;border:0}</style>
<div id="result">RUNNING</div><iframe id="workspace" src="/valdymas"></iframe>
<script>
const frame=document.getElementById('workspace'),result=document.getElementById('result');let started=false,checks=0;
function check(ok,label){if(!ok)throw Error(label);checks++}
function wait(ms){return new Promise(r=>setTimeout(r,ms))}
async function until(fn){for(let i=0;i<100;i++){if(fn())return;await wait(30)}throw Error('Timed out waiting for workspace fixture')}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  const w=frame.contentWindow,d=w.document,$=id=>d.getElementById(id);
  const nav=name=>d.querySelector('[data-admin-page="'+name+'"]').click();
  const shown=name=>!d.querySelector('[data-admin-panel="'+name+'"]').hidden;
  const field=(id,value,event='change')=>{$(id).value=value;$(id).dispatchEvent(new w.Event(event,{bubbles:true}))};
  await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden&&$('stockEmpty'));
  check(shown('valuation'),'Owner lands on valuation');
  check($('loginPanel').hidden,'Authenticated owner sees no login form');
  check(d.querySelector('.workshop-banner img').getAttribute('src')==='/autovalta-logo.webp?w=520'&&d.querySelector('.workshop-banner img').getAttribute('width')==='2172','Owner same-logo responsive delivery');
  check($('sharedRequests').querySelectorAll('article').length===0,'No invented valuation requests');
  nav('stock');check($('stockEmpty').textContent.includes('prekių nėra'),'Real empty stock message');
  const testCar={id:'11111111-1111-4111-8111-111111111111',name:'Testinis VW Golf',description:'Važiuojantis. <b>Testas</b>',kind:'car',status:'available',market:900,quick:550,asking_price:700,sdk:'TESTCODE',sdk_reviewed:true,revision:1,purchase_cost_cents:50000};
  const testSold={...testCar,id:'22222222-2222-4222-8222-222222222222',status:'sold',name:'Parduotas automobilis'};
  const testPart={...testCar,id:'33333333-3333-4333-8333-333333333333',kind:'part',name:'Detalė'};
  w.__stock=[testCar,testSold,testPart];$('stockRefresh').click();
  await until(()=>!$('stockRefresh').disabled&&$('sharedList').querySelectorAll('article[data-kind]').length===3);
  const stock=$('sharedList'),car=stock.querySelector('[data-kind="car"][data-status="available"]');
  const draftButton=Array.from(car.querySelectorAll('button')).find(b=>b.textContent==='Paruošti skelbimo tekstą');
  check(!!draftButton&&stock.querySelectorAll('div.manual-listing-draft').length===1,'Only available car gets manual draft');
  draftButton.click();await until(()=>!car.querySelector('div.manual-listing-draft').hidden);
  let draft=car.querySelector('textarea');
  check(draft.readOnly&&draft.value.includes('Testinis VW Golf')&&draft.value.includes('700')&&!draft.value.includes('550')&&!draft.value.includes('500')&&draft.value.includes('SDK: TESTCODE'),'Car draft contains reviewed asking price, not quick-sale price or cost');
  check(draft.value.includes('<b>Testas</b>')&&!car.querySelector('.manual-listing-draft b'),'Draft is plain text, not executable markup');
  check(!draft.value.includes('+370')&&!draft.value.includes('autovalta.lt'),'No invented or configured contacts added');
  check(car.textContent.includes('Skelbimas nepaskelbtas'),'Manual draft never claims publication');
  w.__stock[0]={...testCar,market:850,revision:2};draftButton.click();
  await until(()=>!draftButton.disabled);
  check(car.querySelector('div.manual-listing-draft').hidden&&draft.value===''&&car.textContent.includes('duomenys pasikeitė'),'Stale price prevents preparing draft');
  w.__stock[0]={...testCar,status:'sold',revision:2};draftButton.click();
  await until(()=>!draftButton.disabled);
  check(car.querySelector('div.manual-listing-draft').hidden&&car.textContent.includes('duomenys pasikeitė'),'Sold status prevents draft from stale card');
  w.__stock[0]={...testCar,asking_price:undefined,sdk:undefined,sdk_reviewed:false,revision:2};$('stockRefresh').click();
  await until(()=>$('sharedList').querySelector('[data-kind="car"][data-status="available"]')!==car&&!$('stockRefresh').disabled);
  const pending=$('sharedList').querySelector('[data-kind="car"][data-status="available"]');
  Array.from(pending.querySelectorAll('button')).find(b=>b.textContent==='Paruošti skelbimo tekstą').click();
  await until(()=>!pending.querySelector('div.manual-listing-draft').hidden);
  check(pending.querySelector('textarea').value.includes('Testinis VW Golf')&&!pending.querySelector('textarea').value.includes('SDK:')&&pending.querySelector('div.manual-listing-draft button').hidden,'Private draft remains available without exposing an unreviewed offer');
  w.__stock=[];$('stockRefresh').click();
  await until(()=>!$('stockRefresh').disabled&&$('sharedList').querySelectorAll('article[data-kind]').length===0);

  for(const size of [320,390,1440]){
   frame.style.width=size+'px';await wait(40);
   for(const name of ['valuation','stock','buy','transport','ads','radar','clients','finance','settings']){
    nav(name);await wait(35);
    if(name==='ads'){
     await until(()=>$('adPlanList').querySelector('.ad-plan-card'));
     $('adPlanList').querySelector('details').open=true;await wait(20);
     check($('adPlanList').querySelectorAll('.ad-plan-card').length===7,'Seven private drafts at width '+size);
     check($('adPlanList').querySelectorAll('img').length===7&&Array.from($('adPlanList').querySelectorAll('img')).every(img=>img.getAttribute('src')==='/autovalta-logo.webp?w=520'),'Advertising previews use only the approved logo');
     check($('adPlanList').querySelectorAll('section')[1].querySelectorAll('.ad-plan-card').length===0,'Transport drafts remain disabled');
    }
    check(shown(name),'Owner panel '+name+' '+size);
    check(d.querySelectorAll('[data-admin-panel]:not([hidden])').length===1,'One owner panel '+name+' '+size);
    check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Owner horizontal overflow '+name+' '+size+' '+d.documentElement.scrollWidth+'/'+d.documentElement.clientWidth);
   }
  }
  frame.style.width='390px';nav('ads');
  await until(()=>$('adPlanList').querySelectorAll('.ad-plan-card').length===7&&!$('adPlanRefresh').disabled);
  check($('adPlanStatus').textContent.includes('Nepaskelbtas'),'Advertising status never claims publication');
  check($('adPlanList').textContent.includes('+37060000001')&&!$('adPlanList').textContent.includes('100000'),'Private plan uses configured contact, not budget');
  const adReads=w.__adReads;$('adPlanRefresh').click();await until(()=>w.__adReads>adReads&&!$('adPlanRefresh').disabled);
  $('adPlanSettings').click();
  check(shown('settings'),'Advertising settings shortcut opens the central configuration');
  await until(()=>$('settingsEmail').value==='kontaktas@example.test'&&!$('settingsSave').disabled);
  check($('settingsOperator').value==='Testinis vykdytojas','Operator setting loaded');
  check($('settingsPhone').value==='+37060000001','Phone setting loaded');
  check($('settingsTerritory').value==='Klaipėda ir Švėkšna','Territory loaded');
  check($('settingsTransport').checked===false,'Transport stays inactive');
  check($('settingsAdBuy').checked===true&&$('settingsAdTransport').checked===false,'Only private buy planning defaults on');
  await until(()=>$('websiteReadiness').textContent.includes('Privatus režimas'));
  check($('websiteReadiness').textContent.includes('Viešas paleidimas dar neįjungtas'),'Private launch readiness explained');
  check($('settingsPickupDetails').value==='Tik testinis atsiėmimas.','Configured customer information loaded');
  const complete=d.querySelector('#websiteReadiness button[aria-label="Papildyti: Dalių pristatymo galimybės"]');
  check(!!complete,'Missing customer information has direct action');complete.click();
  check($('settingsCustomerInfo').open&&d.activeElement===$('settingsDeliveryDetails'),'Readiness action opens correct editor');
  field('settingsDeliveryDetails','Tik testinis pristatymas.\nSuderinama iš anksto.','input');
  field('settingsEmail','naujas@example.test','input');field('settingsPhone','+370 600 00001','input');
  $('settingsForm').requestSubmit();
  await until(()=>w.__settingsWrites.length===1&&$('settingsStatus').textContent.includes('išsaugoti'));
  check(w.__settingsWrites[0].revision===4,'Settings update uses current revision');
  check(w.__settingsWrites[0].email==='naujas@example.test'&&w.__settingsWrites[0].phone==='+37060000001','Contact edit normalized and submitted');
  check(!Object.hasOwn(w.__settingsWrites[0],'public_launch')&&!Object.hasOwn(w.__settingsWrites[0],'public_enabled'),'Saving contacts never launches website');
  check(w.__settingsWrites[0].advertising_plan.buy===true&&w.__settingsWrites[0].advertising_plan.transport===false,'Private planning switches saved without publication permission');
  check(w.__settingsWrites[0].pickup_details==='Tik testinis atsiėmimas.'&&w.__settingsWrites[0].delivery_details==='Tik testinis pristatymas.\nSuderinama iš anksto.','Customer information and paragraphs saved with settings');
  nav('clients');await until(()=>$('customerList').querySelectorAll('article').length===2&&!$('customerRefresh').disabled);
  check($('customerList').textContent.includes('Testinis Jonas')&&$('customerList').textContent.includes('Testinė Rasa'),'Real customer records visible');
  check($('customerList').textContent.includes('Privatus įrašas')&&$('customerList').textContent.includes('Iš svetainės'),'Private and public source labels');
  check($('customerList').querySelector('a[href="tel:+37060000002"]'),'Customer call link');
  check($('customerList').querySelector('a[href="mailto:jonas@example.test"]'),'Customer email link');
  check(!$('customerList').querySelector('img[src="x"]')&&$('customerList').textContent.includes('<img src=x'),'Customer text is escaped');
  check($('customerList').querySelectorAll('.customer-photos img').length===2,'Only private valid customer image paths rendered');
  check($('customerList').querySelector('.customer-photos a').rel==='noopener noreferrer','Customer image opens securely');
  check($('customerPage').textContent==='1–2'&&$('customerPrevious').disabled&&$('customerNext').disabled,'Customer count and pagination');
  field('customerStatusFilter','new');await until(()=>!$('customerRefresh').disabled&&$('customerList').querySelectorAll('article').length===1);
  let query=new URL(w.__queries.at(-1),w.location.origin);
  check(query.searchParams.get('status')==='new','Status filter goes to backend');
  field('customerServiceFilter','transport');await until(()=>!$('customerRefresh').disabled&&$('customerList').querySelectorAll('article').length===0);
  check($('customerList').textContent.includes('Užklausų pagal šiuos filtrus nėra'),'No matching customers state');
  field('customerStatusFilter','');await until(()=>!$('customerRefresh').disabled&&$('customerList').textContent.includes('Testinė Rasa'));
  field('customerSearch','BMW 320','input');await until(()=>new URL(w.__queries.at(-1),w.location.origin).searchParams.get('q')==='BMW 320'&&!$('customerRefresh').disabled);
  query=new URL(w.__queries.at(-1),w.location.origin);
  check(query.searchParams.get('service')==='transport'&&query.searchParams.get('q')==='BMW 320','Service and search go to backend together');
  check(query.searchParams.get('offset')==='0'&&query.searchParams.get('limit')==='50','New filter resets pagination');
  nav('buy');d.querySelector('[data-customer-service="buy"]').click();
  await until(()=>shown('clients')&&!$('customerRefresh').disabled&&$('customerList').textContent.includes('Testinis Jonas'));
  query=new URL(w.__queries.at(-1),w.location.origin);
  check(query.searchParams.get('service')==='buy'&&!query.searchParams.has('status')&&!query.searchParams.has('q'),'Purchase shortcut clears stale filters');
  let card=$('customerList').querySelector('article');
  w.__deferWrite=true;
  let contact=Array.from(card.querySelectorAll('button')).find(b=>b.textContent.includes('Susisiekta'));
  contact.click();await until(()=>w.__clientWrites.length===1&&w.__resolveWrite);
  check(Array.from(card.querySelectorAll('button')).every(b=>b.disabled),'Customer status controls locked during save');
  contact.click();await wait(25);check(w.__clientWrites.length===1,'Repeated status tap cannot duplicate save');
  check(w.__clientWrites[0].id==='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'&&w.__clientWrites[0].status==='contacted'&&w.__clientWrites[0].revision===3,'Correct id, status and revision sent');
  w.__resolveWrite();await until(()=>$('customerStatus').textContent.includes('išsaugota')&&$('customerList').querySelector('.contacted'));
  card=$('customerList').querySelector('article');
  check(card.querySelector('.customer-badge').textContent==='Susisiekta','Saved status displayed from refreshed record');
  Array.from(card.querySelectorAll('button')).find(b=>b.textContent==='Užbaigti').click();
  await until(()=>w.__clientWrites.length===2&&$('customerList').querySelector('.done'));
  check(w.__clientWrites[1].revision===4&&w.__clientWrites[1].status==='done','Next status update uses refreshed revision');
  card=$('customerList').querySelector('article');
  check(Array.from(card.querySelectorAll('button')).some(b=>b.textContent==='Grąžinti į naujas'),'Finished inquiry can be reopened');
  w.__failWrite=true;Array.from(card.querySelectorAll('button')).find(b=>b.textContent==='Grąžinti į naujas').click();
  await until(()=>$('customerStatus').textContent.includes('kitame lange'));
  check(Array.from(card.querySelectorAll('button')).every(b=>!b.disabled),'Conflict re-enables actions and shows error');
  check(card.querySelector('.customer-badge').textContent==='Užbaigta','Failed update does not invent a status change');
  w.__deferRead=true;$('customerRefresh').click();await until(()=>!!w.__resolveRead);
  w.__deferAdRead=true;nav('ads');await until(()=>!!w.__resolveAdRead);
  nav('settings');await until(()=>!$('settingsSave').disabled&&$('settingsEmail').value==='naujas@example.test');
  $('sharedLogout').click();await until(()=>$('sharedAdmin').hidden&&!$('loginPanel').hidden&&!w.__session);
  w.__resolveRead();w.__resolveAdRead();await wait(70);
  check($('adPlanList').children.length===0&&$('adPlanStatus').textContent==='','Logout clears private advertising previews and fences late responses');
  check($('customerList').children.length===0,'Logout clears customer records');
  check($('customerSearch').value===''&&$('customerStatusFilter').value===''&&$('customerServiceFilter').value==='','Logout clears customer filters');
  check($('settingsPhone').value===''&&$('settingsEmail').value===''&&$('settingsOperator').value==='','Logout clears private contact fields');
  check($('settingsPickupDetails').value===''&&$('settingsDeliveryDetails').value==='','Logout clears customer information editors');
  check($('websiteReadiness').textContent===''&&$('customerPage').textContent==='','Logout clears readiness and pagination');
  check(!$('localArchive').open&&$('localArchive').hidden,'Logout closes local owner archive');
  // Inspect the entire owner UI, including hidden panels. body.textContent also
  // includes our injected mock script, which necessarily contains fixture names.
  const ownerText=$('shared').textContent;
  check(!ownerText.includes('Testinis Jonas')&&!ownerText.includes('Testinė Rasa'),'Late response cannot restore logged-out customer data');
  check(w.__unexpected.length===0,'Only expected workspace API requests: '+w.__unexpected.join(';'));
  check(w.__errors.length===0,'No workspace JavaScript errors: '+w.__errors.join(';'));
  result.textContent='PASS '+checks+' owner browser assertions';
 }catch(e){result.textContent='FAIL '+checks+' '+e.message;console.error(e)}
});
</script>'''


@contextmanager
def fixture_server():
    source = (ROOT / 'auto_parts.html').read_text(encoding='utf-8')
    page = source.replace('<script type="module">', MOCK + '<script type="module">', 1).encode()
    logo = (ROOT / 'autovalta-logo.png').read_bytes()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == '/test-owner':
                content, kind = PARENT.encode(), 'text/html; charset=utf-8'
            elif self.path.startswith('/valdymas'):
                content, kind = page, 'text/html; charset=utf-8'
            elif re.fullmatch(r'/api/image/[ab]{64}',self.path):
                content, kind = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII='), 'image/png'
            elif self.path == '/autovalta-logo.png':
                content, kind = logo, 'image/png'
            elif self.path.startswith('/autovalta-logo.webp?'):
                from auto_parts_image_delivery import logo_response
                kind, content = logo_response(self.path.partition('?')[2])
            elif self.path in ('/auto_parts_notifications.js', '/auto_parts_notifications_sw.js'):
                content, kind = (ROOT / self.path[1:]).read_bytes(), 'application/javascript; charset=utf-8'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()


class OwnerWebsiteTests(unittest.TestCase):
    @unittest.skipUnless(NODE, 'Node unavailable')
    def test_owner_javascript_syntax(self):
        source = (ROOT / 'auto_parts.html').read_text(encoding='utf-8')
        scripts = re.findall(r'<script(?:\s[^>]*)?>(.*?)</script>', source, re.S)
        scripts += [re.search(r'<script>(.*?)</script>', s, re.S).group(1) for s in (MOCK, PARENT)]
        with tempfile.TemporaryDirectory() as tmp:
            for index, script in enumerate(scripts):
                path = pathlib.Path(tmp) / f'owner-{index}.mjs'
                path.write_text(script, encoding='utf-8')
                run = subprocess.run([NODE, '--check', str(path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(CHROME, 'Chromium unavailable')
    def test_owner_workspace_in_browser(self):
        with fixture_server() as base, tempfile.TemporaryDirectory() as profile:
            run = subprocess.run([
                CHROME, '--headless=new', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
                '--no-first-run', '--disable-background-networking', f'--user-data-dir={profile}',
                '--window-size=1600,1200', '--virtual-time-budget=18000', '--dump-dom', base + '/test-owner',
            ], capture_output=True, text=True, timeout=45)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            match = re.search(r'<div id="result">([^<]+)</div>', run.stdout)
            self.assertIsNotNone(match, run.stdout[:1000])
            result = match.group(1)
            self.assertRegex(result, r'^PASS \d+ owner browser assertions$', result)
            self.assertGreaterEqual(int(result.split()[1]), 100)
            print(result, flush=True)

    @unittest.skipUnless(CHROME and os.getenv('AUTOVALTA_SCREENSHOT_DIR'), 'Screenshots requested separately')
    def test_capture_owner_fixture_screenshot(self):
        target = pathlib.Path(os.environ['AUTOVALTA_SCREENSHOT_DIR']).resolve()
        target.mkdir(parents=True, exist_ok=True)
        with fixture_server() as base:
            for name, size, path in (
                ('admin-mobile', '390,1200', '/valdymas?view=clients'),
                ('admin-settings-mobile', '390,2800', '/valdymas?skiltis=nustatymai'),
                ('admin-advertising-mobile', '390,1800', '/valdymas?view=ads'),
            ):
                with self.subTest(view=name), tempfile.TemporaryDirectory() as profile:
                    output = target / (name + '.png')
                    run = subprocess.run([
                        CHROME, '--headless=new', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
                        '--no-first-run', '--disable-background-networking', f'--user-data-dir={profile}',
                        '--hide-scrollbars', '--window-size=' + size, '--virtual-time-budget=2500',
                        '--screenshot=' + str(output), base + path,
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                    self.assertTrue(output.exists() and output.stat().st_size > 1000)


if __name__ == '__main__':
    unittest.main()
