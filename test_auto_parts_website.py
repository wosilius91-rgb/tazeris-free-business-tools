"""Isolated customer-website browser checks. Fixture data never reaches production."""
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
from urllib.parse import urlparse
from io import BytesIO

from PIL import Image
from contextlib import contextmanager

from test_auto_parts_recognition_ui import browser_profile

ROOT = pathlib.Path(__file__).resolve().parent
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
NODE = shutil.which("node")
PHOTO = "/api/image/" + "a" * 64
PHOTO2 = "/api/image/" + "b" * 64
RADIO = "11111111-1111-4111-8111-111111111111"
SOLD = "22222222-2222-4222-8222-222222222222"
CAR = "33333333-3333-4333-8333-333333333333"
FIXTURE = {"items": [
    {"id": RADIO, "name": "Dacia radijas", "description": "Tik testinis radijo įrašas", "quick": 34.56, "status": "available", "kind": "part", "photos": [PHOTO, PHOTO2]},
    {"id": SOLD, "name": "Parduotas starteris", "description": "Testinė parduota detalė", "quick": 27, "status": "sold", "kind": "part", "photos": [PHOTO]},
    {"id": CAR, "name": "Testinis automobilis", "description": "Testinė transporto priemonė", "asking_price": 700, "sdk": "TESTCODE", "status": "available", "kind": "car", "photos": []},
]}

MOCK = r"""<script>
window.__requests=0;window.__unexpected=0;window.__errors=[];window.__writes=[];
window.__failNext=false;window.__delayNext=false;window.__resolveInquiry=null;window.__inquiryUnauthorized=false;
window.__empty=false;window.__itemsFailure=false;window.__pageReads=[];window.__detailReads=[];window.__heldPages=[];window.__heldDetails=[];window.__holdNextPage=false;window.__holdNextDetail=false;window.__pageFailureOnce=false;window.__badCursorOnce=false;window.__pageUnauthorized=false;window.__detailUnauthorized=false;window.__honorAbort=false;
const fixtureVariant=new URLSearchParams(location.search).get('fixture')||'private';
window.__itemsFailure=fixtureVariant==='catalog-failure';
window.__stock=FIXTURE.items;
if(fixtureVariant==='long-name')window.__stock[0].name='Testinė detalė '+'Ž'.repeat(200-'Testinė detalė '.length);
if(fixtureVariant==='large')window.__stock=Array.from({length:500},(_,i)=>({id:(i+1).toString(16).padStart(8,'0')+'-0000-4000-8000-000000000000',name:i===499?'Retas testinis žibintas':'Testinė prekė '+String(i+1).padStart(3,'0'),description:'Tik sintetinė prekė '+(i+1),quick:500-i,asking_price:500-i,sdk:'TESTCODE',status:'available',kind:i%5===0?'car':'part',photos:['/api/image/'+'a'.repeat(64),'/api/image/'+'b'.repeat(64)]}));
window.__copyCalls=[];window.__shareCalls=[];window.__clipboardMode='success';window.__shareMode='success';window.__resolveCopy=null;window.__resolveShare=null;
Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.__copyCalls.push(text);if(window.__clipboardMode==='failure')throw new DOMException('Fixture copy denied','NotAllowedError');if(window.__clipboardMode==='pending')await new Promise(resolve=>window.__resolveCopy=resolve)}}});
Object.defineProperty(navigator,'share',{configurable:true,value:async data=>{window.__shareCalls.push(data);if(window.__shareMode==='cancel')throw new DOMException('Fixture share cancelled','AbortError');if(window.__shareMode==='failure')throw new DOMException('Fixture share denied','NotAllowedError');if(window.__shareMode==='pending')await new Promise(resolve=>window.__resolveShare=resolve)}});
Object.defineProperty(navigator,'canShare',{configurable:true,value:()=>true});
window.__config={name:'AUTOVALTA',phone:fixtureVariant==='configured'?'+37060000001':'',email:'',territory:'Testinė teritorija',transport_details:'Testinis tralo aprašymas',services:{buy:true,transport:false,parts:true},mode:fixtureVariant==='public'?'public':'private',accepting_inquiries:true,privacy_contact:'Testinis kontaktas',inquiry_photos:{max_count:3,max_bytes:1048576,max_dimension:1600}};
window.addEventListener('error',e=>{if(e.message)window.__errors.push(e.message)});
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
window.fetch=async (url,options={})=>{
 const method=options.method||'GET',path=new URL(url,location.origin);
 const response=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json'}});
 if(path.pathname==='/api/website/items'&&method==='GET'){
  window.__requests++;window.__pageReads.push({url,params:Object.fromEntries(path.searchParams),signal:options.signal});
  if(window.__pageUnauthorized)return response({error:'Prisijunkite'},401);
  if(window.__itemsFailure||window.__pageFailureOnce){window.__pageFailureOnce=false;return response({error:'Testinis laikinas sutrikimas'},503)}
  if(window.__badCursorOnce&&path.searchParams.has('cursor')){window.__badCursorOnce=false;return response({error:'Kursorius nebegalioja'},400)}
  const query=(path.searchParams.get('q')||'').trim().toLocaleLowerCase('lt'),kind=path.searchParams.get('kind')||'all',sort=path.searchParams.get('sort')||'default';
  const rows=(window.__empty?[]:window.__stock).filter(item=>(kind==='all'||item.kind===kind)&&(!query||(item.name+' '+item.description).toLocaleLowerCase('lt').includes(query)));
  const price=item=>item.kind==='car'?item.asking_price:item.quick;if(sort==='low')rows.sort((a,b)=>price(a)-price(b));if(sort==='high')rows.sort((a,b)=>price(b)-price(a));
  const offset=Number((path.searchParams.get('cursor')||'fixture:0').split(':')[1]),next=offset+24;
  const page={items:rows.slice(offset,next),total:rows.length,has_more:next<rows.length,next_cursor:next<rows.length?'fixture:'+next:null};
  if(!query&&kind==='all'&&sort==='default'&&!offset)page.featured=(window.__empty?[]:window.__stock).find(item=>item.status==='available')||null;
  if(window.__holdNextPage){window.__holdNextPage=false;await new Promise((resolve,reject)=>{window.__heldPages.push({resolve,reject,params:Object.fromEntries(path.searchParams),signal:options.signal});if(window.__honorAbort)options.signal?.addEventListener('abort',()=>reject(new DOMException('Fixture timeout','AbortError')),{once:true})})}
  return response(page);
 }
 if(/^\/api\/website\/items\/[0-9a-f-]{36}$/.test(path.pathname)&&method==='GET'){
  window.__detailReads.push({url,signal:options.signal});
  if(window.__detailUnauthorized)return response({error:'Prisijunkite'},401);
  if(window.__itemsFailure)return response({error:'Testinis prekės sutrikimas'},503);
  const id=path.pathname.split('/').pop(),item=window.__empty?null:window.__stock.find(item=>item.id===id);
  if(window.__holdNextDetail){window.__holdNextDetail=false;await new Promise(resolve=>window.__heldDetails.push({resolve,id,signal:options.signal}))}
  return item?response({item}):response({error:'Prekė nepasiekiama'},404);
 }
 if(url==='/api/website/config'&&method==='GET')return response(window.__config);
 if(url==='/api/website/inquiries'&&method==='POST'){
  const data=JSON.parse(options.body);window.__writes.push(data);
  if(window.__failNext){window.__failNext=false;return response({error:'Testinis išsaugojimo sutrikimas. Bandykite dar kartą.'},503)}
  if(window.__delayNext){window.__delayNext=false;await new Promise(resolve=>window.__resolveInquiry=resolve)}
  if(window.__inquiryUnauthorized)return window.__inquiryUnauthorized==='plain'?new Response('Session expired',{status:401,headers:{'Content-Type':'text/plain'}}):response({error:'Prisijunkite'},401);
  return response({ok:true,id:'44444444-4444-4444-8444-444444444444',reference:'AV-TEST-0001',mode:window.__config.mode,duplicate:false});
 }
 window.__unexpected++;throw Error('Unexpected request '+method+' '+url);
};
</script>""".replace("FIXTURE", json.dumps(FIXTURE, ensure_ascii=False))

PARENT = r"""<!doctype html><meta charset="utf-8"><title>Isolated AUTOVALTA browser test</title>
<style>body{margin:0}iframe{display:block;width:390px;height:850px;border:0}</style>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine"></iframe>
<script>
const frame=document.getElementById('site'),result=document.getElementById('result');
let checks=0,started=false;
function check(ok,label){if(!ok)throw Error(label);checks++}
function wait(ms){return new Promise(r=>setTimeout(r,ms))}
async function until(fn,label='fixture'){for(let i=0;i<100;i++){if(fn())return;await wait(30)}const w=frame.contentWindow,d=w.document;throw Error('Timed out waiting for '+label+'; photo status='+d.getElementById('photoStatus')?.textContent+'; previews='+d.getElementById('inquiryPhotoList')?.children.length+'; submit disabled='+d.getElementById('submitInquiry')?.matches(':disabled')+'; JS errors='+w.__errors?.join(';'))}
async function run(){
 if(started)return;started=true;
 try{
  const w=frame.contentWindow,d=w.document,$=id=>d.getElementById(id);
  const nav=name=>d.querySelector('[data-view="'+name+'"]').click();
  const shown=name=>!d.querySelector('[data-page="'+name+'"]').hidden;
  const input=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))};
  const pickPhotos=files=>{const transfer=new w.DataTransfer();for(const file of files)transfer.items.add(file);$('inquiryPhotos').files=transfer.files;$('inquiryPhotos').dispatchEvent(new w.Event('change',{bubbles:true}))};
  async function photoFile(width,height,color){const canvas=d.createElement('canvas');canvas.width=width;canvas.height=height;const ctx=canvas.getContext('2d');ctx.fillStyle=color;ctx.fillRect(0,0,width,height);const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));return new w.File([blob],'synthetic-'+width+'x'+height+'-'+color.slice(1)+'.png',{type:'image/png'})}
  await until(()=>$('cards')&&$('cards').querySelector('[data-item-id="11111111-1111-4111-8111-111111111111"]')&&!$('submitInquiry').matches(':disabled'));
  check(d.title.includes('AUTOVALTA'),'Brand title');
  check(shown('home'),'Home shown');
  check(d.querySelectorAll('[data-page]:not([hidden])').length===1,'Only one page shown');
  check(d.querySelector('.brand img').getAttribute('src')==='/autovalta-logo.webp?w=260'&&d.querySelector('.brand img').getAttribute('srcset').includes('w=520'),'Responsive derivative of original logo');
  check(!d.querySelector('#sharedAdmin'),'Separate customer and administrator UI');
  check(!d.body.textContent.includes('+370 600 00000'),'No invented phone number');
  check(!d.querySelector('a[href^="tel:"]'),'No call link without configured phone');
  check(!d.querySelector('.tag.demo'),'No invented catalogue entries');
  check(!$('heroTerritory').hidden&&$('heroTerritory').textContent.includes('Testinė teritorija'),'Configured territory visible in first-screen offer');
  check(d.querySelector('.hero h1').textContent.includes('pardavimas')&&Array.from(d.querySelectorAll('a[data-view="transport"]')).every(n=>n.hidden),'Car-first landing does not advertise transport');
  check(!$('businessIdentityBlock').hidden&&$('businessIdentity').textContent==='Testinis kontaktas','Configured business identity visible in contacts');
  check($('footerBusinessIdentity').textContent==='Testinis kontaktas','Same configured identity in footer');
  check($('footerFacebook').hidden,'Facebook contact stays hidden in the private preview');
  check(d.querySelectorAll('[data-page="buy"] .steps article').length===3&&d.querySelectorAll('[data-page="transport"] .steps article').length===3&&$('partsGuide').querySelectorAll('li').length===3,'Three honest steps for each service');
  for(const size of [320,360,390,768,1440]){
   frame.style.width=size+'px';await wait(60);
   for(const name of ['home','buy','transport','parts','contact','privacy']){
    nav(name);await wait(15);
    check(shown(name),'Page '+name+' '+size);
    check(d.querySelectorAll('[data-page]:not([hidden])').length===1,'Only one page '+name+' '+size);
    check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Horizontal overflow '+size+' '+name+' '+d.documentElement.scrollWidth+'/'+d.documentElement.clientWidth);
    if(name==='parts'){
     $('partsGuide').open=true;await wait(15);
     check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Expanded parts guide fits '+size);
     $('partsGuide').open=false;
    }
   }
  }
  frame.style.width='390px';nav('parts');
  check(w.location.pathname==='/svetaine/dalys','Actual catalogue route');
  check($('cards').querySelectorAll('article').length===3,'Only actual fixture stock');
  input('search','Dacia');await until(()=>!$('refresh').disabled&&$('cards').querySelectorAll('article').length===1,'global search');
  check($('cards').querySelectorAll('article').length===1,'Search filter');
  const card=$('cards').querySelector('article');
  check(card.querySelector('img').getAttribute('src')==='/api/image/'+'a'.repeat(64)+'?w=480'&&card.querySelector('img').srcset.includes('?w=960 2x'),'Inventory preview uses responsive derivatives');
  check(card.querySelector('.price').textContent.includes('34,56'),'Fast-sale price');
  const hit=card.querySelector('.photo-open');
  check(!!hit&&!$('lightbox').open,'Photo enlargement available');
  hit.click();
  check($('lightbox').open&&!$('modal').open,'Photo opens independently of details');
  check($('lbImage').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Full-size original image');
  check($('lbCount').textContent==='1 / 2','Photo counter');
  $('lbNext').click();
  check($('lbImage').getAttribute('src')==='/api/image/'+'b'.repeat(64)&&$('lbCount').textContent==='2 / 2','Next full-screen photo');
  $('lbPrev').click();
  check($('lbImage').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Previous full-screen photo');
  $('lbZoom').click();
  check($('lbStage').classList.contains('zoomed')&&$('lbZoom').getAttribute('aria-pressed')==='true','2x zoom');
  $('lbZoom').click();
  check(!$('lbStage').classList.contains('zoomed'),'Reset zoom');
  $('lightbox').dispatchEvent(new w.KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));
  check($('lbCount').textContent==='2 / 2','Keyboard photo navigation');
  $('lbClose').click();
  check(!$('lightbox').open&&!$('modal').open,'Close photo only');
  card.querySelector('.cardbody button').click();
  check($('modal').open&&$('modalTitle').textContent==='Dacia radijas','Product details');
  const gallery=$('modalBody').querySelector('.gallery');
  gallery.querySelectorAll(':scope > button')[1].click();
  check(gallery.querySelector('img').getAttribute('src')==='/api/image/'+'b'.repeat(64)+'?w=480','Product gallery next preview');
  gallery.querySelector('.photo-open').click();
  check($('lightbox').open&&$('modal').open,'Enlargement from product gallery');
  $('lbClose').click();
  check(!$('lightbox').open&&$('modal').open,'Return to unchanged product details');
  $('modalBody').querySelector('button.btn:not(.secondary)').click();
  check(shown('contact')&&!$('modal').open,'Item inquiry route');
  check($('service').value==='parts'&&$('vehicle').value==='Dacia radijas','Selected item prefilled');
  check(!$('inquiry').checkValidity(),'Contact fields required');
  input('customerName','Testinis klientas');input('customerPhone','+37060000002');
  input('place','Klaipėda');input('notes','Tik izoliuotas testas');
  $('consent').checked=true;$('consent').dispatchEvent(new w.Event('change',{bubbles:true}));
  check($('inquiry').checkValidity(),'Completed contact form valid');
  check(!$('photoAttachments').hidden,'Attachment picker appears when supported by server');
  const largePhoto=await photoFile(2000,1000,'#1d6e9a'),smallPhoto=await photoFile(64,48,'#981d45'),otherPhoto=await photoFile(60,40,'#597b23');
  pickPhotos([largePhoto]);
  check($('submitInquiry').matches(':disabled'),'Submit waits for photo processing');
  await until(()=>$('inquiryPhotoList').children.length===1&&!$('submitInquiry').matches(':disabled'));
  check($('inquiryPhotoList').textContent.includes('1600 × 800'),'Phone photo resized with original aspect ratio');
  check($('inquiryPhotoList').querySelector('img').src.startsWith('data:image/jpeg;base64,'),'Prepared image preview is JPEG');
  pickPhotos([new w.File(['not an image'],'damaged.jpg',{type:'image/jpeg'})]);
  await until(()=>$('photoStatus').classList.contains('error')&&!$('submitInquiry').matches(':disabled'));
  check($('inquiryPhotoList').children.length===1,'Invalid photo leaves already selected photo intact');
  pickPhotos([smallPhoto,otherPhoto,largePhoto]);
  check($('photoStatus').classList.contains('error')&&$('inquiryPhotoList').children.length===1,'Too many photos rejected without losing selected photo');
  pickPhotos([smallPhoto,otherPhoto]);
  await until(()=>$('inquiryPhotoList').children.length===3&&!$('submitInquiry').matches(':disabled'),'two more distinct photo preparations');
  check($('addInquiryPhotos').disabled,'Three-photo limit enforced');
  $('inquiryPhotoList').lastElementChild.querySelector('button').click();
  check($('inquiryPhotoList').children.length===2&&!$('addInquiryPhotos').disabled,'An attachment can be removed before sending');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Contact with image previews fits '+size)}
  $('inquiry').querySelector('[data-view="privacy"]').click();
  check(shown('privacy'),'Privacy information opens from acknowledgement');
  const privacy=d.querySelector('[data-page="privacy"]');
  check($('consent').closest('label').textContent.trim()==='Susipažinau su privatumo informacija.','Form acknowledges notice without pretending consent is the contractual processing basis');
  check(privacy.textContent.includes('prieš sudarant sutartį')&&privacy.textContent.includes('Užbaigtas užklausas peržiūrime'),'Privacy explains precontract purpose and completed-inquiry retention criteria');
  check(privacy.textContent.includes('atsarginės kopijos')&&privacy.querySelector('a[href="https://vdai.lrv.lt/lt/"]')?.rel==='noopener noreferrer','Privacy explains backup limit and links to the official regulator');
  d.querySelector('[data-page="privacy"] [data-view="contact"]').click();
  check(shown('contact')&&$('customerName').value==='Testinis klientas'&&$('customerPhone').value==='+37060000002'&&$('notes').value==='Tik izoliuotas testas'&&$('consent').checked,'Reading privacy preserves the completed inquiry');
  check($('inquiryPhotoList').children.length===2,'Reading privacy retains attachment previews');
  w.__failNext=true;$('inquiry').requestSubmit();
  await until(()=>w.__writes.length===1&&!$('submitInquiry').matches(':disabled')&&!$('formresult').hidden);
  check($('formresult').textContent.includes('sutrikimas'),'Backend failure explained');
  check($('vehicle').value==='Dacia radijas'&&$('customerPhone').value==='+37060000002'&&$('notes').value==='Tik izoliuotas testas','Failed save preserves form');
  const failed=w.__writes[0];
  check(failed.item_id==='11111111-1111-4111-8111-111111111111'&&failed.consent===true,'Correct linked item and consent');
  check(typeof failed.request_id==='string'&&/^[0-9a-f-]{36}$/i.test(failed.request_id),'Idempotency key');
  check(failed.photos.length===2&&failed.photos.every(photo=>photo.mime==='image/jpeg'&&w.atob(photo.data).length<=1048576),'Actual inquiry carries bounded JPEG attachments');
  check($('inquiryPhotoList').children.length===2&&$('inquiryPhotoList').querySelector('img').src==='data:image/jpeg;base64,'+failed.photos[0].data,'Failed submission keeps the exact prepared attachments');
  w.__delayNext=true;$('inquiry').requestSubmit();
  await until(()=>w.__writes.length===2&&!!w.__resolveInquiry);
  check($('submitInquiry').matches(':disabled'),'Save is locked while pending');
  $('inquiry').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
  await wait(50);check(w.__writes.length===2,'Double submit creates no second request');
  check(w.__writes[1].request_id===failed.request_id,'Unchanged retry reuses idempotency key');
  check(JSON.stringify(w.__writes[1].photos)===JSON.stringify(failed.photos),'Retry uses the same image bytes');
  check($('inquiryPhotoList').querySelector('button').matches(':disabled'),'Attachments locked during pending save');
  w.__resolveInquiry();
  await until(()=>!$('submitInquiry').matches(':disabled')&&!$('formresult').hidden&&$('formresult').textContent.includes('AV-TEST-0001'));
  check($('formresult').textContent.includes('AV-TEST-0001'),'Saved reference displayed');
  check($('customerPhone').value===''&&$('notes').value==='','Successful save clears personal fields');
  check($('inquiryPhotoList').children.length===0&&!$('addInquiryPhotos').disabled,'Confirmed save clears attachments');
  input('customerName','Testinis klientas');input('customerPhone','+37060000002');input('vehicle','Testinė detalė');input('place','Klaipėda');$('consent').checked=true;
  pickPhotos([smallPhoto]);await until(()=>$('inquiryPhotoList').children.length===1&&!$('submitInquiry').matches(':disabled'));
  w.__failNext=true;$('inquiry').requestSubmit();await until(()=>w.__writes.length===3&&!$('submitInquiry').matches(':disabled'));
  $('inquiryPhotoList').querySelector('button').click();w.__failNext=true;$('inquiry').requestSubmit();await until(()=>w.__writes.length===4&&!$('submitInquiry').matches(':disabled'));
  check(w.__writes[3].request_id!==w.__writes[2].request_id&&!Object.hasOwn(w.__writes[3],'photos'),'Changed attachments receive a new idempotency key and empty photos preserve legacy payload');
  $('inquiry').requestSubmit();await until(()=>w.__writes.length===5&&!$('submitInquiry').matches(':disabled')&&$('customerName').value==='');
  const savedPhotoLimits=w.__config.inquiry_photos;delete w.__config.inquiry_photos;await w.loadPreviewConfig();
  check($('photoAttachments').hidden,'No decorative upload control without server capability');
  w.__config.inquiry_photos=savedPhotoLimits;await w.loadPreviewConfig();
  nav('transport');d.querySelector('[data-page="transport"] [data-service]').click();
  check(shown('contact')&&$('service').value==='transport','Private transport planning inquiry');
  check($('placeLabel').textContent.includes('Iš kur'),'Transport route label');
  nav('home');d.querySelector('.hero [data-service]').click();
  check(shown('contact')&&$('service').value==='buy','Purchase inquiry route');
  nav('home');d.querySelector('.headerphone').click();
  check(shown('contact'),'Missing phone goes to inquiry');
  check($('serviceTerritory').textContent.includes('Testinė teritorija'),'Configured territory');
  check($('transportDetails').textContent.includes('Testinis tralo aprašymas'),'Private transport information');
  const savedTerritory=w.__config.territory,savedIdentity=w.__config.privacy_contact;
  w.__config.territory='<img src=x onerror=alert(1)>';w.__config.privacy_contact='<strong>Testinis vykdytojas</strong>';await w.loadPreviewConfig();
  check($('heroTerritory').textContent.includes('<img src=x')&&!$('heroTerritory').querySelector('img'),'Configured territory rendered as safe text');
  check($('businessIdentity').textContent==='<strong>Testinis vykdytojas</strong>'&&!$('businessIdentity').querySelector('strong'),'Configured identity rendered as safe text');
  w.__config.territory='';w.__config.privacy_contact='';await w.loadPreviewConfig();
  check($('heroTerritory').hidden&&$('territoryBlock').hidden&&$('footerTerritory').hidden,'No invented territory when not configured');
  check($('businessIdentityBlock').hidden&&$('footerBusinessIdentity').hidden&&$('privacyContact').hidden,'No invented business identity when not configured');
  w.__config.territory=savedTerritory;w.__config.privacy_contact=savedIdentity;await w.loadPreviewConfig();
  nav('parts');input('search','');$('kind').value='car';$('kind').dispatchEvent(new w.Event('change'));
  await until(()=>!$('refresh').disabled&&$('cards').querySelectorAll('article').length===1,'global car filter');
  check($('cards').querySelectorAll('article').length===1,'Car filter');
  $('kind').value='all';$('kind').dispatchEvent(new w.Event('change'));
  $('sort').value='low';$('sort').dispatchEvent(new w.Event('change'));
  await until(()=>!$('refresh').disabled&&$('cards').firstElementChild?.dataset.itemId==='22222222-2222-4222-8222-222222222222','global ascending price');
  check($('cards').firstElementChild.dataset.itemId==='22222222-2222-4222-8222-222222222222','Ascending price');
  $('cards').firstElementChild.querySelector('.cardbody button').click();
  check($('modalBody').textContent.includes('parduota'),'Sold status');
  check(!$('modalBody').querySelector('button.btn:not(.secondary)'),'No sold-item inquiry');
  $('close').click();
  $('sort').value='high';$('sort').dispatchEvent(new w.Event('change'));
  await until(()=>!$('refresh').disabled&&$('cards').firstElementChild?.dataset.itemId==='33333333-3333-4333-8333-333333333333','global descending price');
  check($('cards').firstElementChild.dataset.itemId==='33333333-3333-4333-8333-333333333333','Descending price');
  input('search','NO SUCH PART');await until(()=>!$('refresh').disabled&&!!$('cards').querySelector('.empty'),'no matching server result');
  check($('cards').querySelector('.empty'),'No-results state');
  $('cards').querySelector('.empty button').click();await until(()=>!$('refresh').disabled&&$('cards').querySelectorAll('article').length===3,'reset global search');
  check($('search').value===''&&$('kind').value==='all'&&$('cards').querySelectorAll('article').length===3,'Reset filters');
  const requests=w.__requests;$('refresh').click();
  await until(()=>!$('refresh').disabled&&w.__requests===requests+1);
  check(w.__requests===requests+1,'Refresh catalogue');
  w.__itemsFailure=true;$('refresh').click();await until(()=>!$('refresh').disabled);
  check($('cards').querySelectorAll('article').length===3,'Transient catalogue failure preserves received inventory');
  check($('status').textContent.toLocaleLowerCase('lt').includes('nepavyko')||$('status').textContent.toLocaleLowerCase('lt').includes('sutrik'),'Catalogue failure visible');
  w.__itemsFailure=false;w.__empty=true;$('refresh').click();await until(()=>!$('refresh').disabled);
  check($('cards').querySelectorAll('article').length===0,'Empty stock never replaced with fake inventory');
  check($('cards').querySelector('.empty'),'True empty-stock state');
  check(w.__unexpected===0,'Only supported same-origin API requests');
  check(w.__errors.length===0,'No JavaScript errors: '+w.__errors.join(';'));
  w.history.replaceState(null,'','/svetaine/supirkimas');w.dispatchEvent(new w.PopStateEvent('popstate'));
  check(shown('buy'),'History navigation');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(e){result.textContent='FAIL '+checks+' '+e.message;console.error(e)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
}
frame.addEventListener('load',run);
</script>"""

CONFIGURED_PARENT = r"""<!doctype html><meta charset="utf-8"><title>Contact and service modes</title>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine?fixture=configured"></iframe>
<script>
const frame=document.getElementById('site'),result=document.getElementById('result');let started=false,checks=0;
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn){for(let i=0;i<100;i++){if(fn())return;await new Promise(r=>setTimeout(r,30))}throw Error('Timed out waiting for configured fixture')}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  let w=frame.contentWindow,d=w.document;
  await until(()=>d.querySelector('.headerphone[href="tel:+37060000001"]'));
  check(d.querySelector('.headerphone').textContent.includes('+37060000001'),'Configured phone visible');
  check(Array.from(d.querySelectorAll('a[href^="tel:"]')).every(x=>x.getAttribute('href')==='tel:+37060000001'),'All call links use configured number');
  check(!d.body.textContent.includes('+370 600 00000'),'No placeholder number');
  check(w.__errors.length===0,'No configured-mode errors');
  frame.src='/svetaine?fixture=public';
  await new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
  w=frame.contentWindow;d=w.document;
  await until(()=>d.getElementById('submitInquiry')&&!d.getElementById('submitInquiry').matches(':disabled'));
  const fb=d.getElementById('footerFacebook');
  check(!fb.hidden&&fb.href==='https://www.facebook.com/autovalta/'&&fb.relList.contains('noopener')&&fb.relList.contains('noreferrer'),'Public footer links only to the official Facebook business page');
  d.querySelector('[data-view="transport"]').click();
  check(d.querySelector('[data-page="transport"]').textContent.toLocaleLowerCase('lt').includes('ruošiama')||d.querySelector('[data-page="transport"]').textContent.toLocaleLowerCase('lt').includes('planuojama'),'Inactive transport described accurately');
  const transportButton=d.querySelector('[data-page="transport"] [data-service]');
  check(!transportButton||transportButton.hidden||transportButton.disabled||transportButton.getAttribute('aria-disabled')==='true','Inactive public transport cannot be ordered');
  const option=d.querySelector('#service option[value="transport"]');
  check(!option||option.disabled||option.hidden,'Inactive public transport excluded from form');
  check(!Array.from(d.querySelectorAll('a[href="/valdymas"]')).some(x=>x.offsetParent!==null),'Private admin link absent publicly');
  const info=d.querySelector('[data-customer-info="pickup_details"]');
  check(info.textContent.includes('suderinkite')&&!d.getElementById('partsPurchaseInfo').hidden,'Missing details explain agreement without invented location');
  w.__config.pickup_details='Testinis atsiėmimas.\n<img src=x onerror=alert(1)>';
  w.__config.delivery_details='Tik testinis pristatymo tekstas.';w.__config.payment_details='Tik testinis atsiskaitymo tekstas.';
  w.__config.buy_details='Tik testinė supirkimo sąlyga.';w.applyConfig(w.__config);
  check(info.textContent===w.__config.pickup_details&&!info.querySelector('img'),'Customer information renders literal text and paragraphs safely');
  check(!d.getElementById('buyInformation').hidden&&d.getElementById('buyInformation').textContent.includes(w.__config.buy_details),'Configured buying details visible');
  d.querySelector('[data-view="parts"]').click();
  await until(()=>d.querySelector('#cards .cardbody button'));
  d.querySelector('#cards .cardbody button').click();
  const terms=d.querySelector('#modalBody .purchase-details');
  check(!!terms&&terms.textContent.includes(w.__config.delivery_details)&&terms.textContent.includes(w.__config.payment_details),'Product carries configured collection delivery and payment information');
  terms.open=true;
  for(const size of [320,390]){frame.style.width=size+'px';await new Promise(r=>setTimeout(r,30));check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2&&d.getElementById('modal').scrollWidth<=d.getElementById('modal').clientWidth+2,'Expanded customer terms fit '+size)}
  d.getElementById('close').click();
  await until(()=>!d.getElementById('modal').open);
  d.querySelector('#cards [data-item-id="33333333-3333-4333-8333-333333333333"] .cardbody button').click();
  check(!d.querySelector('#modalBody .purchase-details').textContent.includes(w.__config.delivery_details),'Part-specific delivery conditions are not reused for a car');
  d.getElementById('close').click();
  w.__config.services.parts=false;w.__config.services.buy=false;w.applyConfig(w.__config);
  check(d.getElementById('partsPurchaseInfo').hidden&&d.getElementById('buyInformation').hidden,'Inactive public services hide their customer details');
  check(w.__writes.length===0&&w.__unexpected===0,'Public fixture performed no unexpected writes');
  check(w.__errors.length===0,'No public-mode errors');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(e){result.textContent='FAIL '+checks+' '+e.message;console.error(e)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>"""

ITEM_LINK_PARENT = r"""<!doctype html><meta charset="utf-8"><title>Product links and sharing</title>
<style>body{margin:0}iframe{display:block;width:390px;height:850px;border:0}</style>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine/dalys?preke=11111111-1111-4111-8111-111111111111"></iframe>
<script>
const frame=document.getElementById('site'),result=document.getElementById('result');
const RADIO='11111111-1111-4111-8111-111111111111',SOLD='22222222-2222-4222-8222-222222222222',CAR='33333333-3333-4333-8333-333333333333';
let started=false,checks=0,w,d;
const $=id=>d.getElementById(id),wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn,label){for(let i=0;i<100;i++){if(fn())return;await wait(30)}throw Error('Timed out: '+label+'; path='+w.location.pathname+w.location.search+'; modal='+$('modal')?.open+'; errors='+w.__errors?.join(';'))}
function input(id,value){$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))}
function route(query){w.history.pushState(null,'','/svetaine/dalys'+query);w.dispatchEvent(new w.PopStateEvent('popstate'))}
async function navigate(path){check(w.__unexpected===0&&w.__errors.length===0,'Previous page has no unexpected requests or JS errors');const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));frame.src=path;await ready;w=frame.contentWindow;d=w.document;await until(()=>$('submitInquiry')&&!$('submitInquiry').matches(':disabled')&&!$('refresh').disabled&&$('modalTitle').textContent!=='Kraunama prekė…','new page ready')}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  w=frame.contentWindow;d=w.document;
  await until(()=>$('modal').open&&$('copyItemLink')&&!$('submitInquiry').matches(':disabled'),'fresh item link');
  const expected=w.location.origin+'/svetaine/dalys?preke='+RADIO;
  check(!d.querySelector('[data-page="parts"]').hidden,'Fresh link opens catalogue');
  check($('modalTitle').textContent==='Dacia radijas'&&d.title==='Dacia radijas | AUTOVALTA','Fresh link opens exact product and title');
  check($('modalBody').querySelector('.gallery img').getAttribute('src')==='/api/image/'+'a'.repeat(64)+'?w=480','Fresh link preview derives from exact inventory photo');
  check($('modalBody').querySelector('.detailprice').textContent.includes('34,56')&&$('modalBody').querySelector('.detailstatus').textContent.includes('PARDUODAMA'),'Exact price and availability');
  check($('shareItem').hidden&&$('copyItemLink').textContent==='Kopijuoti nuorodą','Private mode only offers copying despite native sharing capability');
  check(!$('itemAccessNote').hidden&&$('itemAccessNote').textContent.includes('prisijungus'),'Private link explains required access');
  check(w.__copyCalls.length===0&&w.__shareCalls.length===0&&w.__writes.length===0,'Opening product triggers no sharing, clipboard write or inquiry');
  const initialReads=w.__requests;
  w.__clipboardMode='pending';$('copyItemLink').click();
  await until(()=>!!w.__resolveCopy,'pending clipboard');
  check($('copyItemLink').disabled&&!$('itemLinkStatus').textContent.includes('nukopijuota'),'No copy success before clipboard confirms');
  $('copyItemLink').click();check(w.__copyCalls.length===1,'Pending copy prevents duplicate actions');
  w.__resolveCopy();await until(()=>!$('copyItemLink').disabled,'clipboard completion');
  check(w.__copyCalls[0]===expected&&$('itemLinkStatus').textContent==='Nuoroda nukopijuota.','Confirmed copy contains canonical same-origin product URL');
  w.__clipboardMode='failure';$('copyItemLink').click();await until(()=>!$('copyItemLink').disabled&&!$('itemLinkFallback').hidden,'manual copy fallback');
  check($('itemLinkUrl').readOnly&&$('itemLinkUrl').value===expected,'Failed clipboard exposes exact readonly URL');
  check(d.activeElement===$('itemLinkUrl')&&$('itemLinkUrl').selectionEnd===$('itemLinkUrl').value.length,'Manual copy URL selected');
  check($('itemLinkStatus').classList.contains('error')&&!$('itemLinkStatus').textContent.includes('nukopijuota.'),'Failed clipboard never claims success');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2&&$('modal').scrollWidth<=$('modal').clientWidth+2,'Product and copy fallback fit '+size)}
  $('close').click();await until(()=>!$('modal').open&&!new URLSearchParams(w.location.search).has('preke'),'close fresh link');
  check(w.location.pathname==='/svetaine/dalys'&&!d.querySelector('[data-page="parts"]').hidden,'Closing fresh link stays in catalogue');
  input('search','automobilis');$('kind').value='car';$('kind').dispatchEvent(new w.Event('change'));$('sort').value='low';$('sort').dispatchEvent(new w.Event('change'));
  await until(()=>!$('refresh').disabled&&$('cards').querySelectorAll('article').length===1,'filtered server catalogue');const filteredReads=w.__requests;
  route('?preke='+RADIO.toUpperCase());await until(()=>$('modalTitle').textContent==='Dacia radijas'&&!!$('itemInquiry'),'detail outside current filter');
  check($('modalTitle').textContent==='Dacia radijas'&&$('modal').open,'Valid UUID opens exact product even when current filters exclude it');
  check($('search').value==='automobilis'&&$('kind').value==='car'&&$('sort').value==='low'&&$('cards').children.length===1,'Opening link preserves all catalogue filters');
  $('close').click();await until(()=>!$('modal').open,'close unowned link');
  $('cards').querySelector('.cardbody button').click();
  check(new URLSearchParams(w.location.search).get('preke')===CAR&&$('modalTitle').textContent==='Testinis automobilis','Opening card creates exact product URL');
  w.history.back();await until(()=>!$('modal').open&&!w.location.search,'Back closes product');
  check($('search').value==='automobilis'&&$('cards').children.length===1,'Back retains filtered catalogue');
  w.history.forward();await until(()=>$('modal').open&&$('modalTitle').textContent==='Testinis automobilis','Forward restores product');
  check(new URLSearchParams(w.location.search).get('preke')===CAR,'Forward restores matching URL');
  $('close').click();await until(()=>!$('modal').open&&!w.location.search,'Close returns to preceding catalogue history entry');
  check(w.__requests===filteredReads,'Product navigation never refetches the catalogue after filters are applied');
  route('?preke='+RADIO);await until(()=>!!$('modalBody').querySelector('.photo-open'),'filtered direct detail photo');$('modalBody').querySelector('.photo-open').click();
  check($('lightbox').open,'Direct-link photo enlarges');
  w.history.back();await until(()=>!$('modal').open&&!$('lightbox').open,'Back closes product and enlarged photo');
  route('?preke='+RADIO);await until(()=>!!$('itemInquiry'),'filtered direct detail inquiry');$('itemInquiry').click();
  check(w.location.pathname==='/svetaine/kontaktai'&&!w.location.search&&!$('modal').open,'Product inquiry has clean contact URL');
  check($('service').value==='parts'&&$('vehicle').value==='Dacia radijas','Direct-link inquiry prefilled for exact part');
  input('customerName','Testinė prekės užklausa');input('customerPhone','+37060000002');input('place','Klaipėda');$('consent').checked=true;$('inquiry').requestSubmit();
  await until(()=>w.__writes.length===1&&!$('submitInquiry').matches(':disabled'),'direct-link inquiry save');
  check(w.__writes[0].item_id===RADIO&&w.__writes[0].vehicle==='Dacia radijas','Submitted inquiry binds exact linked inventory id');
  check($('formresult').textContent.includes('AV-TEST-0001'),'Direct-link inquiry receives real save confirmation');
  await navigate('/svetaine/dalys?preke='+encodeURIComponent('<img src=x onerror=window.__injected=true>'));
  check($('modal').open&&$('modalTitle').textContent==='Prekės nuoroda neteisinga.','Malformed fresh UUID gives clear message');
  check(!$('modalBody').querySelector('img')&&!w.__injected&&!$('modalBody').textContent.includes('<img'),'Malformed URL never becomes markup or echoed unsafe text');
  check(!$('copyItemLink')&&!$('itemInquiry'),'Invalid link cannot share or create falsely linked inquiry');
  route('?preke='+RADIO+'&preke='+CAR);
  check($('modalTitle').textContent==='Prekės nuoroda neteisinga.','Ambiguous duplicate product parameters rejected');
  await navigate('/svetaine/dalys?preke=99999999-9999-4999-8999-999999999999');
  check($('modalTitle').textContent==='Prekė nepasiekiama.'&&$('itemLinkError').textContent.includes('kataloge nėra'),'Unknown fresh UUID has honest unavailable state');
  check(!$('modalBody').querySelector('.detailprice')&&!$('itemInquiry'),'Missing product never displays invented stock or inquiry binding');
  $('modalBody').querySelector('button').click();check(!$('modal').open&&!w.location.search,'Unavailable-product return clears URL');
  await navigate('/svetaine/dalys?fixture=catalog-failure&preke='+RADIO);
  check($('modalTitle').textContent==='Nepavyko įkelti prekės.','Product endpoint failure distinguished from missing product');
  w.__itemsFailure=false;$('modalBody').querySelector('button').click();await until(()=>$('modalTitle').textContent==='Dacia radijas'&&!!$('copyItemLink'),'retry exact product');
  check(new URLSearchParams(w.location.search).get('preke')===RADIO&&w.__detailReads.length===2&&w.__requests===1,'Retry retains exact product and only requests its detail endpoint');
  await navigate('/svetaine/dalys?fixture=public&preke='+SOLD);
  check($('modalBody').querySelector('.detailstatus').textContent==='PARDUOTA'&&!$('itemInquiry'),'Sold fresh link shows sold status and no item inquiry');
  check($('modalBody').querySelector('.detailprice').textContent.includes('27'),'Sold link retains real recorded price');
  await navigate('/svetaine/dalys?fixture=public&preke='+RADIO);
  check(!$('shareItem').hidden&&$('itemAccessNote').hidden,'Public mode offers native share without private-access notice');
  check(w.__shareCalls.length===0&&w.__copyCalls.length===0,'Public link never shares automatically');
  w.__shareMode='cancel';$('shareItem').click();await until(()=>!$('shareItem').disabled,'cancelled share');
  check(w.__shareCalls.length===1&&$('itemLinkStatus').hidden&&w.__copyCalls.length===0,'User cancellation is quiet and never copies automatically');
  w.__shareMode='failure';$('shareItem').click();await until(()=>!$('shareItem').disabled,'failed share');
  check($('itemLinkStatus').classList.contains('error')&&$('itemLinkStatus').textContent.includes('Kopijuoti nuorodą'),'Native failure provides copy action without claiming delivery');
  w.__shareMode='pending';$('shareItem').click();await until(()=>!!w.__resolveShare,'pending native share');
  $('shareItem').click();check(w.__shareCalls.length===3&&$('shareItem').disabled,'Only one native share window at a time');
  check(w.__shareCalls[2].url===expected&&w.__shareCalls[2].title==='Dacia radijas | AUTOVALTA','Native share receives exact product title and clean canonical URL');
  w.__resolveShare();await until(()=>!$('shareItem').disabled,'native share completion');
  check($('itemLinkStatus').textContent==='Dalinimosi langas uždarytas.'&&w.__copyCalls.length===0,'Native completion never claims copied link or delivery to recipient');
  Object.defineProperty(w.navigator,'share',{configurable:true,value:undefined});w.applyConfig(w.__config);
  check($('shareItem').hidden&&!$('copyItemLink').hidden,'Browser without native share retains copy control');
  $('copyItemLink').click();await until(()=>!$('copyItemLink').disabled,'public copy');
  check(w.__copyCalls[0]===expected&&$('itemLinkStatus').textContent==='Nuoroda nukopijuota.','Public copy works without native share');
  Object.defineProperty(w.navigator,'clipboard',{configurable:true,value:undefined});$('copyItemLink').click();await until(()=>!$('copyItemLink').disabled,'missing clipboard fallback');
  check(!$('itemLinkFallback').hidden&&$('itemLinkUrl').value===expected&&!$('itemLinkStatus').textContent.includes('nukopijuota.'),'Missing Clipboard API retains accurate manual fallback');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2&&$('modal').scrollWidth<=$('modal').clientWidth+2,'Public detail and link field fit '+size)}
  w.__config.mode='private';w.applyConfig(w.__config);
  check($('shareItem').hidden&&!$('itemAccessNote').hidden&&$('modalTitle').textContent==='Dacia radijas','Mode update preserves product and immediately explains private access');
  check(w.__writes.length===0&&w.__unexpected===0&&w.__errors.length===0,'Sharing performed no external requests, inquiry writes or JS errors');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(e){result.textContent='FAIL '+checks+' '+e.message;console.error(e)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>"""


LONG_ITEM_PARENT = r"""<!doctype html><meta charset="utf-8"><title>Complete linked product name</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1100px;border:0}</style>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine/dalys?fixture=long-name"></iframe>
<script>
const frame=document.getElementById('site'),result=document.getElementById('result');let started=false,checks=0,w,d;
const $=id=>d.getElementById(id),wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn,label){for(let i=0;i<100;i++){if(fn())return;await wait(30)}throw Error('Timeout: '+label+'; result='+$('formresult')?.textContent)}
function input(id,value){$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  w=frame.contentWindow;d=w.document;await until(()=>$('cards').querySelectorAll('article').length===3&&!$('submitInquiry').matches(':disabled'),'ready');
  const name=w.__stock[0].name;check(name.length===200,'Fixture uses maximum valid inventory name');$('cards').querySelector('[data-item-id="11111111-1111-4111-8111-111111111111"] .cardbody button').click();
  check($('modalTitle').textContent===name,'Product detail preserves full inventory name');$('itemInquiry').click();
  check($('vehicle').maxLength===200&&$('vehicle').value===name,'Linked inquiry accepts full 200-character product name');
  input('customerName','Testinis ilgo pavadinimo klientas');input('customerPhone','+37060000002');input('place','Testinė vieta');$('consent').checked=true;
  check($('inquiry').checkValidity(),'Full linked name does not prevent native form submission');
  for(const width of [320,390]){frame.style.width=width+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Long linked name fits '+width+' px')}
  $('inquiry').requestSubmit();await until(()=>w.__writes.length===1&&$('formresult').textContent.includes('AV-TEST-0001'),'saved full product inquiry');
  check(w.__writes[0].vehicle===name&&w.__writes[0].item_id==='11111111-1111-4111-8111-111111111111','Submitted inquiry preserves complete product name and exact inventory binding');
  check($('customerName').value===''&&$('vehicle').value==='','Confirmed inquiry resets normally');
  input('customerName','Testinis limitas');input('customerPhone','+37060000002');input('place','Testinė vieta');input('vehicle',name+'X');$('consent').checked=true;$('inquiry').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await wait(30);
  check(w.__writes.length===1&&$('formresult').textContent.includes('iki 200 simbolių'),'Over-limit programmatic value is rejected before network submission');
  check(w.__unexpected===0&&w.__errors.length===0,'Long product flow has no unexpected API or JavaScript errors');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>"""


INQUIRY_AUTH_PARENT = r"""<!doctype html><meta charset="utf-8"><title>Private inquiry session expiry</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1100px;border:0}</style>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine"></iframe>
<script>
const frame=document.getElementById('site'),result=document.getElementById('result');let started=false,checks=0,w,d;
const $=id=>d.getElementById(id),wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn,label){for(let i=0;i<100;i++){if(fn())return;await wait(30)}throw Error('Timeout: '+label+'; form='+$('formresult')?.textContent+'; errors='+w.__errors?.join(';'))}
function input(id,value){$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))}
async function scenario(responseType){
 await until(()=>$('cards').querySelectorAll('article').length===3&&!$('submitInquiry').matches(':disabled'),'private fixture ready');
 d.querySelector('[data-view="parts"]').click();$('cards').querySelector('[data-item-id="11111111-1111-4111-8111-111111111111"] .cardbody button').click();$('itemInquiry').click();
 input('customerName','Testinis sesijos klientas');input('customerPhone','+37060000002');input('place','Testinė vieta');input('notes','Išsaugoti šį neužbaigtą tekstą');$('consent').checked=true;
 const bytes=Uint8Array.from(w.atob('iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGOMSilmIAUwkaR6VMOohiGlAQDX0gFREIN0cwAAAABJRU5ErkJggg=='),value=>value.charCodeAt(0)),transfer=new w.DataTransfer();transfer.items.add(new w.File([bytes],'synthetic-draft.png',{type:'image/png'}));$('inquiryPhotos').files=transfer.files;$('inquiryPhotos').dispatchEvent(new w.Event('change',{bubbles:true}));
 await until(()=>$('inquiryPhotoList').children.length===1&&!$('submitInquiry').matches(':disabled'),'draft image');const draftImage=$('inquiryPhotoList').querySelector('img').src;
 w.__inquiryUnauthorized=responseType;w.__delayNext=true;$('inquiry').requestSubmit();await until(()=>!!w.__resolveInquiry&&w.__writes.length===1,'held inquiry post');
 check($('inquiryFields').disabled,'In-flight form remains locked');
 d.querySelector('[data-view="parts"]').click();$('cards').querySelector('[data-item-id="11111111-1111-4111-8111-111111111111"] .cardbody button').click();$('modalBody').querySelector('.photo-open').click();
 check($('modal').open&&$('lightbox').open&&!!$('featured').querySelector('img'),'Private catalogue, detail and original image are open before expiry');
 w.__resolveInquiry();await until(()=>$('formresult').textContent.includes('Sesija baigėsi')&&!$('lightbox').open,'inquiry 401 revokes access');await wait(30);
 check($('cards').querySelectorAll('article').length===0&&!$('featured').querySelector('img'),'POST 401 clears cached private stock and featured photographs');
 check(!$('modalBody').querySelector('img')&&!$('lbImage').hasAttribute('src')&&$('modalTitle').textContent.includes('Prisijunkite'),'POST 401 clears detail and original image and explains sign-in');
 check($('inquiryFields').disabled&&Array.from(d.querySelectorAll('[data-service]')).every(node=>node.disabled),'Expired inquiry access does not re-enable form or service controls');
 check($('customerName').value==='Testinis sesijos klientas'&&$('customerPhone').value==='+37060000002'&&$('vehicle').value==='Dacia radijas'&&$('notes').value==='Išsaugoti šį neužbaigtą tekstą'&&$('consent').checked,'Unsent draft fields remain intact after authentication failure');
 check($('inquiryPhotoList').children.length===1&&$('inquiryPhotoList').querySelector('img').src===draftImage,'Only the visitor selected draft attachment remains for recovery');
 check($('formUnavailable').querySelector('a[href="/valdymas"]')&&$('status').textContent.includes('Sesija baigėsi'),'Expired private session has a direct owner sign-in route');
 $('inquiry').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await wait(30);check(w.__writes.length===1,'Another submission is blocked until access is checked again');
 check(w.__unexpected===0&&w.__errors.length===0,'No unexpected requests or JS errors for '+responseType+' 401');
}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  w=frame.contentWindow;d=w.document;await scenario('json');
  const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));frame.src='/svetaine?case=plain-401';await ready;w=frame.contentWindow;d=w.document;await scenario('plain');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>"""


@contextmanager
def fixture_server(report=None, extra_pages=None):
    source = (ROOT / "auto_parts_preview.html").read_text(encoding="utf-8")
    page = source.replace("<script>", MOCK + "<script>", 1).encode()
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGOMSilmIAUwkaR6VMOohiGlAQDX0gFREIN0cwAAAABJRU5ErkJggg==")
    logo = (ROOT / "autovalta-logo.png").read_bytes()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/test-result" or report is None:
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                self.send_error(400)
                return
            report["result"] = self.rfile.read(length).decode("utf-8", "replace")
            self.send_response(204)
            self.end_headers()
            report["event"].set()

        def do_GET(self):
            if extra_pages and self.path in extra_pages:
                data, kind = extra_pages[self.path].encode(), "text/html; charset=utf-8"
            elif self.path == "/test":
                data, kind = PARENT.encode(), "text/html; charset=utf-8"
            elif self.path == "/test-configured":
                data, kind = CONFIGURED_PARENT.encode(), "text/html; charset=utf-8"
            elif self.path == "/test-item-links":
                data, kind = ITEM_LINK_PARENT.encode(), "text/html; charset=utf-8"
            elif self.path == "/test-inquiry-auth":
                data, kind = INQUIRY_AUTH_PARENT.encode(), "text/html; charset=utf-8"
            elif self.path == "/test-long-item":
                data, kind = LONG_ITEM_PARENT.encode(), "text/html; charset=utf-8"
            elif self.path.startswith("/svetaine"):
                data, kind = page, "text/html; charset=utf-8"
            elif self.path == "/autovalta-logo.png":
                data, kind = logo, "image/png"
            elif urlparse(self.path).path == "/autovalta-logo.webp":
                from auto_parts_image_delivery import logo_response
                kind, data = logo_response(urlparse(self.path).query)
            elif urlparse(self.path).path in (PHOTO, PHOTO2):
                if urlparse(self.path).query:
                    output = BytesIO()
                    with Image.open(BytesIO(png)) as photo:
                        photo.save(output, "WEBP", quality=82)
                    data, kind = output.getvalue(), "image/webp"
                else:
                    data, kind = png, "image/png"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class WebsiteTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "Node unavailable")
    def test_javascript_syntax(self):
        for name in ("auto_parts_preview.html", "auto_parts_preview_login.html"):
            with self.subTest(page=name), tempfile.TemporaryDirectory() as tmp:
                source = (ROOT / name).read_text(encoding="utf-8")
                scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", source, re.S)
                self.assertTrue(scripts)
                for index, script in enumerate(scripts):
                    path = pathlib.Path(tmp) / f"script{index}.js"
                    path.write_text(script, encoding="utf-8")
                    run = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=10)
                    self.assertEqual(run.returncode, 0, run.stderr)
        for name, source in (("mock", MOCK), ("test", PARENT), ("contacts", CONFIGURED_PARENT), ("item-links", ITEM_LINK_PARENT), ("inquiry-auth", INQUIRY_AUTH_PARENT), ("long-item", LONG_ITEM_PARENT)):
            with self.subTest(page=name), tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "fixture.js"
                path.write_text(re.search(r"<script>(.*?)</script>", source, re.S).group(1), encoding="utf-8")
                run = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, 0, run.stderr)

    def run_browser(self, path, minimum_checks):
        # Image decoding, canvas encoding and FileReader use real browser I/O.
        # A virtual-time budget can exhaust the unchanged 3-second JS polling
        # deadline before those operations get CPU time. Keep real timers and
        # receive the complete result from the isolated parent page instead.
        report = {"event": threading.Event()}
        with fixture_server(report) as base, browser_profile() as profile, tempfile.TemporaryFile() as logs:
            browser = subprocess.Popen([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--window-size=1600,1000", base + path,
            ], stdout=logs, stderr=logs)
            try:
                finished = report["event"].wait(45)
            finally:
                browser.terminate()
                try:
                    browser.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    browser.kill()
                    browser.wait(timeout=5)
            logs.seek(0)
            self.assertTrue(finished, logs.read()[-4000:].decode("utf-8", "replace"))
            result = report["result"]
            self.assertRegex(result, r"^PASS \d+ browser assertions$", result)
            self.assertGreaterEqual(int(result.split()[1]), minimum_checks)
            print(result, flush=True)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_customer_website_in_browser(self):
        self.run_browser("/test", 120)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_contact_and_service_modes(self):
        self.run_browser("/test-configured", 10)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_product_links_and_sharing(self):
        self.run_browser("/test-item-links", 50)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_inquiry_401_revokes_private_preview_access(self):
        self.run_browser("/test-inquiry-auth", 20)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_complete_linked_inventory_name_in_inquiry(self):
        self.run_browser("/test-long-item", 10)

    @unittest.skipUnless(CHROME and os.getenv("AUTOVALTA_SCREENSHOT_DIR"), "Screenshots requested separately")
    def test_capture_fixture_screenshots(self):
        """Optional review artifacts with fixture data only; never screenshots of customer records."""
        target = pathlib.Path(os.environ["AUTOVALTA_SCREENSHOT_DIR"]).resolve()
        target.mkdir(parents=True, exist_ok=True)
        with fixture_server() as base:
            for name, size, path in (
                ("home-mobile", "390,844", "/svetaine"),
                ("home-desktop", "1440,1000", "/svetaine"),
                ("catalog-mobile", "390,1000", "/svetaine/dalys"),
                ("contact-mobile", "390,2400", "/svetaine/kontaktai"),
                ("product-link-mobile", "390,1050", "/svetaine/dalys?fixture=public&preke=" + RADIO),
            ):
                with self.subTest(view=name), browser_profile() as profile:
                    output = target / (name + ".png")
                    run = subprocess.run([
                        CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                        "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                        "--hide-scrollbars", "--window-size=" + size, "--virtual-time-budget=2500",
                        "--screenshot=" + str(output), base + path,
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                    self.assertTrue(output.exists() and output.stat().st_size > 1000)


if __name__ == "__main__":
    unittest.main()
