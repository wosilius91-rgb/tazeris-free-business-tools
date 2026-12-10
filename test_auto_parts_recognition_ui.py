"""Photo-to-draft owner UI checks with synthetic local fixtures only.

No provider, live account, customer photo, paid recognition request or external
listing is contacted. The real HTML and browser APIs run against mocked JSON.
"""
import base64
import errno
from contextlib import contextmanager
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent
CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
NODE = shutil.which("node")
PHOTO = "/api/image/" + "d" * 64
PNG = "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGOMSilmIAUwkaR6VMOohiGlAQDX0gFREIN0cwAAAABJRU5ErkJggg=="
DRAFT = {
    "name": "TESTINĖ nešiojama racija",
    "description": "Izoliuoto naršyklės testo radijo ryšio įrenginys. Modelį ir komplektaciją reikia patikslinti.",
    "market": 40, "quick": 32, "kind": "part", "pricing_state": "priced",
    "review_id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    "notice": "Testinis pasiūlymas. Prieš įrašydami patikrinkite būklę ir kainas.",
    "sources": [{"url": "https://example.lt/sintetinis-skelbimas", "price": 40,
                 "title": "Tik sintetinis palyginimas", "verified": True, "currency": "EUR", "condition": "used"},
                {"url": "https://example.co.uk/synthetic-listing", "price": 42,
                 "title": "Synthetic international listing", "verified": False, "original_currency": "GBP", "original_price": 35,
                 "exchange_rate_date": "2026-12-03"},
                {"url": "javascript:alert(1)", "price": 99, "title": "Invalid link"},
                {"url": "https://127.0.0.1/internal", "price": 99, "title": "Invalid local link"}],
}

MOCK = r"""<script>
const recognitionVariant=new URLSearchParams(location.search).get('fixture')||'normal';
const fixturePhoto=PHOTO_VALUE,fixturePng=PNG_VALUE,fixtureDraft=DRAFT_VALUE;
window.__errors=[];window.__unexpected=[];window.__uploads=[];window.__queueWrites=[];
window.__draftWrites=[];window.__approveWrites=[];window.__jobs=[];window.__items=[];
window.__requestReads=0;window.__recognitionReads=0;window.__recognitionTests=0;window.__deferApprove=false;window.__resolveApprove=null;
window.__session=true;window.__queueFailOnce=false;window.__holdQueue=false;window.__heldQueues=[];window.__holdQueueBody=false;window.__heldQueueBodies=[];window.__holdUpload=false;window.__heldUploads=[];window.__holdFocus=false;window.__heldFocus=[];window.__focusReads=[];window.__hideFocus=false;window.__honorAbort=false;
window.__settings={name:'AUTOVALTA',phone:'+37060000001',email:'kontaktas@example.test',operator_name:'Testinis vykdytojas',territory:'Testinė teritorija',transport_details:'',purchase_budget_cents:100000,services:{buy:true,transport:false,parts:true},revision:1,public_launch:false};
const clone=value=>JSON.parse(JSON.stringify(value));
window.__setRunning=id=>{const job=window.__jobs.find(x=>x.id===id);job.recognition={state:'running',attempts:1}};
window.__setReady=(id,priced=true)=>{
 const job=window.__jobs.find(x=>x.id===id);job.status='ready';job.edit_revision++;
 job.recognition={state:'ready',attempts:1};job.draft=clone(fixtureDraft);
 if(!priced){job.draft.market=null;job.draft.quick=null;job.draft.pricing_state='needs_price';job.draft.sources=[];job.draft.notice='Aprašymas parengtas. Patikimų palyginamų kainų trūksta; įrašykite savo kainas.'}
};
window.addEventListener('error',event=>{if(event.message)window.__errors.push(event.message)});
window.addEventListener('unhandledrejection',event=>window.__errors.push(String(event.reason)));
window.fetch=async (url,options={})=>{
 const method=options.method||'GET',path=new URL(url,location.origin),data=options.body?JSON.parse(options.body):null;
 const response=(value,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
 if(path.origin!==location.origin){window.__unexpected.push('External request '+url);throw Error('Fixture must not contact external services')}
 if(path.pathname==='/api/session'&&method==='GET')return response({admin:window.__session});
 if(path.pathname==='/api/logout'&&method==='POST'){window.__session=false;return response({ok:true})}
 if(path.pathname==='/api/login'&&method==='POST'){window.__session=true;return response({ok:true})}
 if(path.pathname==='/api/items'&&method==='GET')return response({items:clone(window.__items)});
 if(path.pathname==='/api/recognition/config'&&method==='GET'){
  window.__recognitionReads++;
  return response({configured:recognitionVariant!=='unconfigured',managed_by_host:true,provider:'Cloudflare Workers AI',model:'synthetic-fixture',account_hint:'…TEST',verified_at:null,daily_attempt_limit:60,attempts_today:0,setup_url:'https://dash.cloudflare.com/',privacy_note:'Tik sintetinis testo konfigūracijos atsakymas.'});
 }
 if(path.pathname==='/api/recognition/config'&&method==='POST'&&data?.action==='test'){
  window.__recognitionTests++;
  return response({configured:true,managed_by_host:true,probe_passed:true,daily_attempt_limit:60,attempts_today:1});
 }
 if(path.pathname==='/api/settings'&&method==='GET')return response(window.__settings);
 if(path.pathname==='/api/notifications/config'&&method==='GET')return response({public_key:'synthetic-fixture-key',active_devices:0,max_devices:5,pending:0,failed:0,last_sent_at:null});
 if(path.pathname==='/api/website/readiness'&&method==='GET')return response({ready:false,public_enabled:false,checks:[{key:'contacts',label:'Testinis privatus režimas',ready:false}]});
 if(path.pathname==='/api/inquiries'&&method==='GET')return response({inquiries:[],has_more:false,next_offset:null});
 if(path.pathname==='/api/upload'&&method==='POST'){
  window.__uploads.push(data);
  if(window.__holdUpload){window.__holdUpload=false;await new Promise((resolve,reject)=>{window.__heldUploads.push({resolve,signal:options.signal});if(window.__honorAbort)options.signal?.addEventListener('abort',()=>reject(new DOMException('Synthetic timeout','AbortError')),{once:true})})}
  return response({photo:fixturePhoto});
 }
 if(path.pathname==='/api/valuation-requests'&&method==='POST'){
  window.__queueWrites.push(data);
  if(!['recognition','search','private_photo'].includes(data.mode))return response({error:'Explicit upload mode required in fixture'},400);
  let job=window.__jobs.find(item=>item.id===data.request_id),created=!job;
  if(job&&(job.mode!==data.mode||job.hint!==data.hint||JSON.stringify(job.photos)!==JSON.stringify(data.photos)))return response({error:'Different immutable upload intent'},409);
  if(!job){
   const manual=data.mode==='search',privatePhoto=data.mode==='private_photo';if(manual&&data.hint.trim().length<3)return response({error:'Search name too short'},400);
   job={id:data.request_id,mode:data.mode,hint:data.hint,status:manual||privatePhoto?'needs_review':'pending',photo:data.photo,photos:data.photos,edit_revision:0,identity:data.hint?{name:data.hint,description:''}:null,draft:null,note:privatePhoto?'Nuotraukos išsaugotos privačiai be automatinio atpažinimo. Įrašykite tikslų modelį arba OEM kodą.':null,search:manual?{state:'queued',name:data.hint,search_id:crypto.randomUUID()}:null,labels:null,recognition:manual||privatePhoto?null:{state:'pending',attempts:0,hint:data.hint},created_at:'2026-12-04T12:00:00+00:00'};window.__jobs.unshift(job);
  }
  const result={ok:true,id:job.id,mode:job.mode,status:job.status,note:job.note,recognition:job.recognition,identity:job.identity,search:job.search,edit_revision:job.edit_revision};
  if(window.__holdQueue){window.__holdQueue=false;await new Promise((resolve,reject)=>{window.__heldQueues.push({resolve,signal:options.signal});if(window.__honorAbort)options.signal?.addEventListener('abort',()=>reject(new DOMException('Synthetic timeout','AbortError')),{once:true})})}
  if(window.__queueFailOnce){window.__queueFailOnce=false;return response({error:'Testinis prarastas atsakymas. Pakartokite veiksmą.'},503)}
  if(window.__holdQueueBody){window.__holdQueueBody=false;const reply=response(result,created?201:200);reply.json=async()=>{await new Promise(resolve=>window.__heldQueueBodies.push({resolve,signal:options.signal}));return clone(result)};return reply}
  return response(result,created?201:200);
 }
 if(path.pathname==='/api/valuation-requests'&&method==='GET'){
  window.__requestReads++;const focus=path.searchParams.get('focus');let jobs=clone(window.__jobs);
  if(focus){window.__focusReads.push(focus);if(window.__hideFocus)jobs=jobs.filter(job=>job.id!==focus);if(window.__holdFocus){window.__holdFocus=false;await new Promise((resolve,reject)=>{window.__heldFocus.push({resolve,signal:options.signal});if(window.__honorAbort)options.signal?.addEventListener('abort',()=>reject(new DOMException('Synthetic timeout','AbortError')),{once:true})})}}
  return response({requests:jobs});
 }
 const search=path.pathname.match(/^\/api\/valuation-requests\/([a-f0-9-]{36})\/search$/);
 if(search&&method==='POST'){
  const job=window.__jobs.find(x=>x.id===search[1]);
  if(!job||data.edit_revision!==job.edit_revision)return response({error:'Pasenęs juodraštis'},409);
  job.edit_revision++;job.status='needs_review';job.recognition=null;job.draft=null;
  job.identity={name:data.name,description:data.description};
  job.search={state:'queued',name:data.name,search_id:crypto.randomUUID()};
  return response({search_id:job.search.search_id,edit_revision:job.edit_revision});
 }
 const recognize=path.pathname.match(/^\/api\/valuation-requests\/([a-f0-9-]{36})\/recognize$/);
 if(recognize&&method==='POST'){
  const job=window.__jobs.find(x=>x.id===recognize[1]);
  if(!job||data.edit_revision!==job.edit_revision)return response({error:'Pasenęs juodraštis'},409);
  job.edit_revision++;job.status='pending';job.identity=job.draft?{name:job.draft.name,description:job.draft.description}:job.identity;
  job.recognition={state:'pending',attempts:0};job.draft=null;job.search=null;
  return response({recognition:job.recognition,edit_revision:job.edit_revision});
 }
 const change=path.pathname.match(/^\/api\/valuation-requests\/([a-f0-9-]{36})\/(draft|approve)$/);
 if(change&&method==='POST'){
  const job=window.__jobs.find(x=>x.id===change[1]);
  if(!job)return response({error:'Testinis juodraštis nerastas'},404);
  if(change[2]==='draft'){
   window.__draftWrites.push({id:job.id,...data});
   const required=['name','description','market','quick','edit_revision'],optional=['kind','purchase_cost','purchased_on','sources','initial_expense'];
   if(required.some(key=>!Object.hasOwn(data,key))||Object.keys(data).some(key=>!required.includes(key)&&!optional.includes(key)))return response({error:'Netikslūs juodraščio laukai'},400);
   const hasCost=Object.hasOwn(data,'purchase_cost'),hasDate=Object.hasOwn(data,'purchased_on');
   if((Object.hasOwn(data,'kind')&&!['car','part'].includes(data.kind))||hasCost!==hasDate)return response({error:'Netikslūs savikainos laukai'},400);
   const expense=data.initial_expense;
   if(expense!=null&&(typeof expense!=='object'||Object.keys(expense).sort().join(',')!=='amount,date,note'||!(Number(expense.amount)>0)||!/^\d{4}-\d{2}-\d{2}$/.test(expense.date)||typeof expense.note!=='string'))return response({error:'Netikslūs išlaidų laukai'},400);
   if(data.edit_revision!==job.edit_revision)return response({error:'Pasenusi testinio juodraščio versija'},409);
   job.edit_revision++;job.status='ready';job.recognition=null;
   const sources=Array.isArray(data.sources)?clone(data.sources):(job.draft?.name===data.name?clone(job.draft.sources||[]):[]);
   job.draft={...clone(job.draft||fixtureDraft),name:data.name,description:data.description,market:data.market,quick:data.quick,kind:data.kind||job.draft?.kind||'part',sources,review_id:crypto.randomUUID(),owner_prepared:true};
   if(['kind','purchase_cost','purchased_on'].some(key=>Object.hasOwn(data,key))){delete job.draft.purchase_cost_cents;delete job.draft.purchased_on;if(hasCost){job.draft.purchase_cost_cents=Math.round(Number(data.purchase_cost)*100);job.draft.purchased_on=data.purchased_on}}
   if(Object.hasOwn(data,'initial_expense')){delete job.draft.initial_expense;if(expense!=null)job.draft.initial_expense={amount_cents:Math.round(Number(expense.amount)*100),date:expense.date,note:expense.note}}
   return response({ok:true,draft:clone(job.draft),edit_revision:job.edit_revision,review_id:job.draft.review_id});
  }
  window.__approveWrites.push({id:job.id,...data});
  if(data.edit_revision!==job.edit_revision||data.review_id!==job.draft.review_id)return response({error:'Patvirtinamas ne paskutinis juodraštis'},409);
  for(const key of ['name','description','market','quick'])if(data[key]!==job.draft[key])return response({error:'Patvirtinimas neatitinka išsaugoto juodraščio'},409);
  if(window.__deferApprove){window.__deferApprove=false;await new Promise(resolve=>window.__resolveApprove=resolve)}
  job.status='completed';window.__items.push({id:job.id,...data,photo:job.photo,photos:job.photos,status:'available',revision:1});
  return response({ok:true,id:job.id,duplicate:false});
 }
 window.__unexpected.push(method+' '+url);throw Error('Unexpected request '+method+' '+url);
};
if(recognitionVariant==='ready'){
 const id='eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee';
 window.__jobs.push({id,status:'pending',photo:fixturePhoto,photos:[fixturePhoto],edit_revision:0,recognition:{state:'pending'},created_at:'2026-12-04T12:00:00+00:00'});window.__setReady(id);
 window.addEventListener('load',()=>{let tries=0;const timer=setInterval(()=>{const button=document.querySelector('#sharedRequests article button');if(button){clearInterval(timer);button.click()}else if(++tries>100)clearInterval(timer)},30)});
}
</script>""".replace("PHOTO_VALUE", json.dumps(PHOTO)).replace("PNG_VALUE", json.dumps(PNG)).replace("DRAFT_VALUE", json.dumps(DRAFT, ensure_ascii=False))

PARENT = r"""<!doctype html><meta charset="utf-8"><title>AUTOVALTA isolated recognition UI</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1200px;border:0}</style>
<div id="result">RUNNING</div><iframe id="workspace" src="/valdymas"></iframe>
<script>
const frame=document.getElementById('workspace'),result=document.getElementById('result');let started=false,checks=0;
function check(ok,label){if(!ok)throw Error(label);checks++}
function wait(ms){return new Promise(resolve=>setTimeout(resolve,ms))}
async function until(fn,label='fixture'){for(let i=0;i<200;i++){if(fn())return;await wait(30)}const w=frame.contentWindow,d=w.document;throw Error('Timed out waiting for '+label+'; upload='+d.getElementById('sharedUploadStatus')?.textContent+'; files='+d.getElementById('sharedPhoto')?.files.length+'; uploads='+w.__uploads?.length+'; queue='+w.__queueWrites?.length+'; JS errors='+w.__errors?.join(';'))}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  let w=frame.contentWindow,d=w.document,$=id=>d.getElementById(id);
  const field=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))};
  const refreshRequests=async()=>{const before=w.__requestReads;$('sharedRequestsRefresh').click();await until(()=>w.__requestReads>before);await wait(30)};
  let photoSequence=0;
  const choosePhoto=()=>{const binary=w.atob(w.fixturePng||FIXTURE_PNG),bytes=new w.Uint8Array(binary.length);for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);const file=new w.File([bytes],'synthetic-recognition-'+(++photoSequence)+'.png',{type:'image/png'}),transfer=new w.DataTransfer();transfer.items.add(file);$('sharedPhoto').files=transfer.files;$('sharedPhoto').dispatchEvent(new w.Event('change',{bubbles:true}))};
  await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden&&w.__recognitionReads>0,'authenticated recognition config');
  check(!$('shared').querySelector('[data-admin-panel="valuation"]').hidden,'Owner starts on valuation');
  check(w.__items.length===0&&w.__approveWrites.length===0,'Fresh fixture has no stock or approval');
  check($('sharedHint').value==='','Identification can begin without a typed product name');
  check($('sharedAutoRecognize').checked,'Photo recognition is automatic by default after owner authorization');
  d.querySelector('[data-admin-page="settings"]').click();
  await until(()=>$('recognitionTest')&&!$('recognitionTest').hidden,'existing recognition diagnostic');
  $('recognitionTest').click();$('recognitionTest').click();
  await until(()=>$('recognitionSetupStatus').textContent.includes('bandymas sėkmingas'),'live diagnostic result fixture');
  check(w.__recognitionTests===1&&w.__uploads.length===0&&w.__queueWrites.length===0,'Diagnostic uses one explicit action, no product upload or stock');
  check($('recognitionSetupStatus').textContent.includes('kainų šaltiniai šiuo bandymu netikrinti'),'Probe does not claim price verification');
  d.querySelector('[data-admin-page="valuation"]').click();
  choosePhoto();
  await until(()=>w.__queueWrites.length===1&&!$('sharedUpload').disabled&&!$('sharedValuation').hidden,'automatic photo upload and private pending draft without another tap');
  const id=w.__queueWrites[0].request_id;
  check(w.__uploads.length===1&&w.__uploads[0].mime==='image/png'&&w.__uploads[0].data.length>0,'Real File is sent to the upload API');
  check(w.__queueWrites[0].photo==='/api/image/'+'d'.repeat(64)&&w.__queueWrites[0].photos.length===1,'Saved image path is queued for recognition');
  check(w.__queueWrites[0].hint===''&&w.__queueWrites[0].mode==='recognition'&&/^[a-f0-9-]{36}$/.test(id),'Photo-only queue explicitly recognizes with a stable request UUID');
  check($('sharedPreview').getAttribute('src')===w.__queueWrites[0].photo&&!$('sharedPreview').hidden,'Uploaded photo remains visible');
  check($('sharedMarket').value===''&&$('sharedQuick').value==='','Pending recognition does not invent zero prices');
  check($('sharedMarket').placeholder&&$('sharedQuick').placeholder,'Unknown prices have readable placeholders');
  check($('sharedCommit').disabled&&w.__approveWrites.length===0,'Pending photo never creates stock');
  field('sharedKind','car');field('sharedPurchaseCost','12.34');field('sharedPurchasedOn','2026-12-03');
  w.__setRunning(id);await refreshRequests();
  check(/atpažįst|tikrinam/i.test($('sharedUploadStatus').textContent),'Running recognition state is explained');
  w.__setReady(id);await refreshRequests();
  await until(()=>$('sharedName').value==='TESTINĖ nešiojama racija'&&!$('sharedCommit').disabled,'ready description and prices');
  check($('sharedKind').value==='car'&&$('sharedPurchaseCost').value==='12.34'&&$('sharedPurchasedOn').value==='2026-12-03','Automatic ready result preserves category, cost and date entered while recognition was pending');
  field('sharedPurchaseCost','');field('sharedKind','part');
  check($('sharedDescription').value.includes('Izoliuoto naršyklės testo'),'Recognized description reaches the editable form');
  check(Number($('sharedMarket').value.replace(',','.'))===40&&Number($('sharedQuick').value.replace(',','.'))===32,'Both proposed prices are displayed');
  check($('sharedRecognitionNote').textContent.includes('Testinis pasiūlymas'),'Price and condition qualification is visible');
  check($('sharedSources').querySelector('a[href="https://example.lt/sintetinis-skelbimas"]'),'Reference listing link is visible');
  check($('sharedSources').querySelector('a[href="https://example.co.uk/synthetic-listing"]'),'Worldwide original listing link is visible');
  check($('sharedSources').textContent.includes('patikrintas originalus pasiūlymas'),'Verified local offer is distinguished from leads');
  check($('sharedSources').querySelector('a[href="https://example.co.uk/synthetic-listing"]').textContent.includes('ne kainos įrodymas'),'Unverified foreign lead is navigation only');
  check(!$('sharedSources').textContent.includes('35 GBP')&&!$('sharedSources').textContent.includes('2026-12-03'),'Unverified foreign price and conversion are not displayed as evidence');
  check($('sharedSources').querySelectorAll('a').length===2,'Unsafe and private links are not rendered');
  check(!$('sharedSources').querySelector('input[type="checkbox"]')&&!$('sharedCommit').disabled,'Approval does not require certifying a source checkbox');
  check(w.__approveWrites.length===0&&w.__items.length===0,'Ready recognition waits for an explicit approval click');
  for(const width of [320,390]){frame.style.width=width+'px';await wait(40);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Ready recognition fits '+width+'px: '+d.documentElement.scrollWidth+'/'+d.documentElement.clientWidth)}
  field('sharedName','Savininko patikslinta TESTINĖ racija');
  check($('sharedMarket').value===''&&$('sharedQuick').value===''&&$('sharedCommit').disabled,'Changing identity invalidates the previous automatic quote');
  check(!$('sharedSources').querySelector('a')&&$('sharedRecognitionNote').textContent.includes('nepatvirtinta'),'Changing identity removes unrelated price evidence');
  field('sharedDescription','Savininko patikslintas testinis aprašymas.');field('sharedMarket','45,50');field('sharedQuick','33,25');
  await refreshRequests();
  check($('sharedName').value==='Savininko patikslinta TESTINĖ racija'&&$('sharedDescription').value==='Savininko patikslintas testinis aprašymas.','Polling cannot replace local identity edits');
  check($('sharedMarket').value==='45,50'&&$('sharedQuick').value==='33,25','Polling cannot replace locally edited prices');
  check(w.__approveWrites.length===0&&w.__draftWrites.length===0,'Editing alone saves no inventory');
  $('sharedDraftSave').click();
  await until(()=>w.__draftWrites.length===1&&!$('sharedDraftSave').disabled,'explicit draft save');
  const saved=w.__draftWrites[0];
  check(saved.id===id&&saved.edit_revision===1,'Draft save targets current request revision');
  check(saved.name==='Savininko patikslinta TESTINĖ racija'&&saved.description==='Savininko patikslintas testinis aprašymas.','Draft save contains edited text');
  check(saved.market===45.5&&saved.quick===33.25,'Lithuanian decimal prices are saved exactly');
  check(saved.kind==='part'&&!Object.hasOwn(saved,'purchase_cost')&&!Object.hasOwn(saved,'purchased_on'),'Draft saves the selected category without inventing unknown acquisition cost');
  check(saved.initial_expense===null,'Unknown additional expenses stay unknown');
  check(w.__approveWrites.length===0&&w.__items.length===0,'Saving a draft never approves it');
  field('sharedQuick','30,75');field('sharedInitialExpense','7,50');field('sharedInitialExpenseDate','2026-12-03');field('sharedInitialExpenseNote','Testinės išlaidos');w.__deferApprove=true;$('sharedCommit').click();
  await until(()=>w.__approveWrites.length===1&&w.__resolveApprove,'pending explicit approval');
  check(w.__draftWrites.length===2,'Final local changes are saved before approval');
  const finalDraft=w.__draftWrites[1],approved=w.__approveWrites[0];
  check(finalDraft.edit_revision===2&&finalDraft.quick===30.75,'Last price edit advances the current draft revision');
  check(approved.id===id&&approved.edit_revision===3&&approved.review_id===w.__jobs.find(x=>x.id===id).draft.review_id,'Approval binds the newly saved review and revision');
  check(approved.name===saved.name&&approved.description===saved.description&&approved.market===45.5&&approved.quick===30.75,'Approval contains the exact owner-edited proposal');
  check(approved.kind==='part'&&!Object.hasOwn(approved,'purchase_cost'),'Unknown acquisition cost stays unknown');
  check(finalDraft.initial_expense.amount==='7.50'&&JSON.stringify(approved.initial_expense)===JSON.stringify(finalDraft.initial_expense),'Explicit approval sends the exact saved additional expenses');
  check(['sharedCommit','sharedName','sharedDescription','sharedMarket','sharedQuick','sharedPhoto','sharedHint','sharedUpload','sharedUploadSearch'].every(id=>$(id).matches(':disabled')),'Approval locks all editable proposal fields and both upload actions');
  $('sharedCommit').click();await wait(40);
  check(w.__approveWrites.length===1&&w.__draftWrites.length===2,'A repeated approval tap cannot submit twice');
  check(w.__items.length===0,'No optimistic stock before server confirmation');
  w.__resolveApprove();
  await until(()=>w.__items.length===1&&$('sharedList').querySelector('article'),'confirmed stock refresh');
  check($('sharedList').textContent.includes('Savininko patikslinta TESTINĖ racija'),'Confirmed item is shown in stock');
  check(w.__items[0].market===45.5&&w.__items[0].quick===30.75,'Confirmed stock keeps final owner prices');
  check($('sharedStatus').textContent.toLocaleLowerCase('lt').includes('patvirtinta')&&!d.querySelector('[data-admin-panel="stock"]').hidden,'Successful explicit approval opens stock and confirms the result');
  d.querySelector('[data-admin-page="valuation"]').click();
  choosePhoto();$('sharedUpload').click();
  await until(()=>w.__queueWrites.length===2&&!$('sharedUpload').disabled,'second photo-only draft');
  const partialId=w.__queueWrites[1].request_id;w.__setReady(partialId,false);await refreshRequests();
  await until(()=>$('sharedName').value==='TESTINĖ nešiojama racija'&&$('sharedRecognitionNote').textContent.includes('trūksta'),'identified item without known prices');
  check($('sharedDescription').value.length>20,'Identification remains usable when comparable prices are absent');
  check($('sharedMarket').value===''&&$('sharedQuick').value==='','Unavailable prices remain blank instead of 0');
  check($('sharedCommit').disabled&&w.__approveWrites.length===1,'Missing prices prevent approval');
  field('sharedName','Mano vietinis patikslinimas');field('sharedDescription','Nebaigtas vietinis testinis aprašymas.');field('sharedMarket','25');field('sharedQuick','19');await refreshRequests();
  check($('sharedName').value==='Mano vietinis patikslinimas'&&$('sharedMarket').value==='25'&&$('sharedQuick').value==='19','Polling preserves manual completion of a partial result');
  check(w.__approveWrites.length===1&&w.__items.length===1,'Manual completion still requires a separate approval click');
  field('sharedKind','car');field('sharedPurchaseCost','12.34');field('sharedPurchasedOn','2026-12-03');field('sharedInitialExpense','50,25');field('sharedInitialExpenseDate','2026-12-04');field('sharedInitialExpenseNote','Testinis parvežimas');$('sharedDraftSave').click();
  await until(()=>w.__draftWrites.length===3&&!$('sharedDraftSave').disabled,'draft including acquisition details');
  const costSave=w.__draftWrites[2];
  check(costSave.id===partialId&&costSave.kind==='car'&&Number(costSave.purchase_cost)===12.34&&costSave.purchased_on==='2026-12-03','Explicit draft save persists category, acquisition cost and date');
  check(costSave.initial_expense.amount==='50.25'&&costSave.initial_expense.date==='2026-12-04'&&costSave.initial_expense.note==='Testinis parvežimas','Draft includes actual additional expenses');
  const otherId='ffffffff-ffff-4fff-8fff-ffffffffffff';
  w.__jobs.unshift({id:otherId,status:'ready',photo:'/api/image/'+'d'.repeat(64),photos:['/api/image/'+'d'.repeat(64)],edit_revision:1,recognition:{state:'ready'},created_at:'2026-12-04T13:00:00+00:00',draft:{name:'KITAS TESTINIS juodraštis',description:'Kitas izoliuotas testinis įrašas.',market:20,quick:16,kind:'part',sources:[],review_id:'abababab-abab-4bab-8bab-abababababab'}});
  await refreshRequests();$('sharedRequests').querySelectorAll('article')[0].querySelector('button').click();
  check($('sharedName').value==='KITAS TESTINIS juodraštis'&&$('sharedKind').value==='part'&&$('sharedPurchaseCost').value==='','Opening another draft does not inherit the previous draft cost or category');
  check($('sharedInitialExpense').value===''&&$('sharedInitialExpenseNote').value==='','Another draft never inherits expenses');
  const savedIndex=w.__jobs.findIndex(job=>job.id===partialId);$('sharedRequests').querySelectorAll('article')[savedIndex].querySelector('button').click();
  check($('sharedName').value==='Mano vietinis patikslinimas'&&$('sharedKind').value==='car'&&Number($('sharedPurchaseCost').value)===12.34&&$('sharedPurchasedOn').value==='2026-12-03','Reopening a saved draft restores its own category, cost and date');
  check($('sharedInitialExpense').value==='50.25'&&$('sharedInitialExpenseDate').value==='2026-12-04'&&$('sharedInitialExpenseNote').value==='Testinis parvežimas','Reopening restores private expense amount, date and note');
  check(w.__approveWrites.length===1&&w.__items.length===1,'Saving and reopening acquisition details never approves stock');
  choosePhoto();$('sharedUpload').click();
  await until(()=>w.__queueWrites.length===3&&!$('sharedUpload').disabled,'third pending photo draft');
  const conflictId=w.__queueWrites[2].request_id;
  check($('sharedKind').value==='part'&&$('sharedPurchaseCost').value==='','New photo draft starts without stale acquisition fields');
  check($('sharedInitialExpense').value===''&&$('sharedInitialExpenseNote').value==='','New draft starts without stale expenses');
  field('sharedName','Savininko pataisymai atpažinimo metu');field('sharedDescription','Testinis savininko tekstas prieš serverio rezultatą.');field('sharedMarket','70');field('sharedQuick','52,25');
  w.__setReady(conflictId);await refreshRequests();
  check($('sharedName').value==='Savininko pataisymai atpažinimo metu'&&$('sharedMarket').value==='70'&&$('sharedQuick').value==='52,25','Recognition completion cannot replace unsaved local edits');
  $('sharedDraftSave').click();await until(()=>w.__draftWrites.length===4&&$('sharedKeepEdits')&&!$('sharedDraftSave').disabled,'revision conflict recovery action');
  check(w.__draftWrites[3].edit_revision===0&&$('sharedCommit').disabled,'Stale draft revision is rejected and cannot be approved');
  check($('sharedDescription').value==='Testinis savininko tekstas prieš serverio rezultatą.'&&$('sharedQuick').value==='52,25','Conflict preserves the owner text and prices');
  $('sharedKeepEdits').click();await until(()=>w.__draftWrites.length===5&&!$('sharedDraftSave').disabled&&$('sharedConflict').hidden,'saving local edits against latest revision');
  const recovered=w.__draftWrites[4],recoveredJob=w.__jobs.find(job=>job.id===conflictId);
  check(recovered.id===conflictId&&recovered.edit_revision===1&&recovered.market===70&&recovered.quick===52.25,'Keep-my-edits action uses the latest server revision and exact owner prices');
  check(recoveredJob.draft.name==='Savininko pataisymai atpažinimo metu'&&recoveredJob.draft.quick===52.25&&!$('sharedCommit').disabled,'Recovered draft is saved and available for explicit approval');
  check(w.__approveWrites.length===1&&w.__items.length===1,'Resolving a draft conflict never automatically approves stock');
  // A fresh manual search invalidates old quotes. A completed search is durable
  // across closing and reopening the private draft, without trusting snippets.
  const openJob=id=>$('sharedRequests').querySelectorAll('article')[w.__jobs.findIndex(job=>job.id===id)].querySelector('button').click();
  openJob(otherId);
  check($('sharedMarket').value==='20','Existing proposal visible before re-search');
  $('sharedManualSearch').open=true;$('sharedFind').click();
  const searched=w.__jobs.find(job=>job.id===otherId);
  await until(()=>searched.search?.state==='queued'&&!$('sharedFind').disabled,'manual search queued');
  check($('sharedMarket').value===''&&$('sharedQuick').value===''&&$('sharedCommit').disabled,'New search invalidates previous prices and approval');
  openJob(conflictId);openJob(otherId);
  check($('sharedManualSearch').open&&$('sharedEvidence').textContent.includes('Ieškoma'),'Reopened queued search resumes in the same form');
  searched.search={...searched.search,state:'needs_review',prices:[{url:'https://example.lt/fixture-listing',title:'Nepatikrintas testinis skelbimas',price:99}],candidates:[],notice:'Nepatikrinta paieškos ištrauka.'};
  await refreshRequests();
  check($('sharedEvidence').querySelector('a[href="https://example.lt/fixture-listing"]'),'Completed search results appear after reopening');
  check($('sharedEvidence').textContent.includes('Nepatikrinta paieškos ištrauka')&&!$('sharedEvidence').querySelector('input[type="checkbox"]').checked&&$('sharedMarket').value==='','Search excerpts remain unconfirmed');
  openJob(conflictId);openJob(otherId);
  check($('sharedManualSearch').open&&$('sharedEvidence').querySelector('a[href="https://example.lt/fixture-listing"]'),'Reopening a completed private search restores its saved evidence');
  check($('sharedMarket').value===''&&$('sharedCommit').disabled,'Restored excerpts do not become sale prices');
  // A calculated quote must disappear if one of its two supporting listings is withdrawn.
  searched.search.prices.push({url:'https://example.lt/second-fixture-listing',title:'Kitas testinis skelbimas',price:101});
  await refreshRequests();openJob(otherId);
  const confirmed=[...$('sharedEvidence').querySelectorAll('input[type="checkbox"]')];
  check(confirmed.length===2,'Two distinct synthetic comparables can be reviewed');
  confirmed[0].click();confirmed[1].click();
  check(Number($('sharedMarket').value)===100&&Number($('sharedQuick').value)===80&&!$('sharedCommit').disabled,'Two confirmed sources produce a manual quote');
  confirmed[0].click();
  check($('sharedMarket').value===''&&$('sharedQuick').value===''&&$('sharedCommit').disabled,'Withdrawing a source invalidates the now unsupported quote');
  confirmed[0].click();
  $('sharedDraftSave').click();
  await until(()=>!$('sharedDraftSave').disabled&&searched.draft?.sources?.length===2,'owner-confirmed evidence saved with private draft');
  check(w.__draftWrites.at(-1).sources.every(s=>s.admin_confirmed&&s.currency==='EUR'),'Private save includes explicitly reviewed evidence');
  check($('sharedSources').textContent.includes('patikrinta administratoriaus'),'Saved quote links identify owner review');
  searched.search={...searched.search,state:'failed',prices:[],candidates:[],error:'Testinė šaltinio klaida.'};
  await refreshRequests();openJob(otherId);
  check($('sharedEvidence').textContent.includes('Testinė šaltinio klaida.'),'Reopened failed search explains the saved failure');
  openJob(conflictId);
  check(Number($('sharedMarket').value)===70,'Existing price is visible before a recognition retry');
  $('sharedRecognize').click();
  await until(()=>w.__jobs.find(job=>job.id===conflictId).recognition?.state==='pending'&&!$('sharedRecognize').disabled,'recognition retry queued');
  check($('sharedMarket').value===''&&$('sharedQuick').value===''&&$('sharedCommit').disabled,'Recognition retry invalidates previous prices while pending');
  check(w.__approveWrites.length===1&&w.__items.length===1,'Manual search and reopening never add stock');
  check(w.__unexpected.length===0,'Only supported same-origin APIs: '+w.__unexpected.join(';'));
  check(w.__errors.length===0,'No recognition JavaScript errors: '+w.__errors.join(';'));
  frame.src='/valdymas?fixture=unconfigured';await new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
  w=frame.contentWindow;d=w.document;$=id=>d.getElementById(id);
  await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden&&w.__recognitionReads>0&&!$('recognitionOpenSettings').hidden,'unconfigured recognition notice');
  check($('recognitionBanner').textContent.trim().length>20,'Missing connection is clearly explained');
  choosePhoto();
  await until(()=>w.__queueWrites.length===1&&!$('sharedUpload').disabled&&!$('sharedValuation').hidden,'photo-only private draft without provider');
  check(w.__uploads.length===1&&w.__queueWrites[0].mode==='private_photo','Without provider authorization selection stores a private photo rather than starts recognition');
  check(w.__jobs[0].recognition===null&&w.__jobs[0].search===null&&w.__jobs[0].status==='needs_review','Private photo never starts an external recognition or search job');
  check($('sharedAutoRecognize').checked&&$('sharedUploadStatus').textContent.includes('OEM'),'Unavailable recognition requests one specific clarification');
  check($('sharedMarket').value===''&&$('sharedQuick').value===''&&$('sharedCommit').disabled,'Unknown identity has no invented prices or approval');
  check(!$('sharedUploadSearch').disabled,'Manual model search remains available without provider authorization');
  check(/prijung|atpažin/i.test($('recognitionOpenSettings').textContent),'Missing connection offers a settings action');
  $('recognitionOpenSettings').click();
  await until(()=>!d.querySelector('[data-admin-panel="settings"]').hidden,'recognition settings panel');
  check(!$('recognitionSetup').hidden,'Connection form opens from the banner');
  check(w.__approveWrites.length===0&&w.__queueWrites.length===1,'Setup navigation does not create stock or additional jobs');
  d.querySelector('[data-admin-page="valuation"]')?.click();
  $('sharedHint').value='President Teddy II';
  choosePhoto();
  await until(()=>w.__queueWrites.length===2&&!$('sharedValuation').hidden,'known model automatically starts the private fallback');
  check(w.__queueWrites[1].mode==='search'&&w.__queueWrites[1].hint==='President Teddy II','Unavailable recognition falls back to search by the owner-provided model');
  const modelJob=w.__jobs.find(job=>job.id===w.__queueWrites[1].request_id);
  check(modelJob.recognition===null&&modelJob.search?.state==='queued','Private fallback never sends the photo for recognition');
  check(w.__approveWrites.length===0&&w.__items.length===0,'Fallback upload never enters stock without approval');
  check(w.__unexpected.length===0&&w.__errors.length===0,'Unconfigured setup uses only expected APIs');
  result.textContent='PASS '+checks+' recognition browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>""".replace("FIXTURE_PNG", json.dumps(PNG))


UPLOAD_PARENT = r"""<!doctype html><meta charset="utf-8"><title>Explicit owner upload actions</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1200px;border:0}</style>
<div id="result">RUNNING</div><iframe id="workspace" src="/valdymas"></iframe>
<script>
const frame=document.getElementById('workspace'),result=document.getElementById('result');let started=false,checks=0,w,d,sequence=0;
const $=id=>d.getElementById(id),wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const controls=['sharedPhoto','sharedHint','sharedAutoRecognize','sharedUpload','sharedUploadSearch'];
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn,label){for(let i=0;i<180;i++){if(fn())return;await wait(30)}throw Error('Timeout: '+label+'; status='+$('sharedUploadStatus')?.textContent+'; errors='+w.__errors?.join(';'))}
function field(value){$('sharedHint').value=value;$('sharedHint').dispatchEvent(new w.Event('input',{bubbles:true}))}
function photo(){$('sharedAutoRecognize').checked=false;const bytes=Uint8Array.from(w.atob(FIXTURE_PNG),value=>value.charCodeAt(0)),transfer=new w.DataTransfer();transfer.items.add(new w.File([bytes],'synthetic-mode-'+(++sequence)+'.png',{type:'image/png'}));$('sharedPhoto').files=transfer.files;$('sharedPhoto').dispatchEvent(new w.Event('change',{bubbles:true}))}
async function idle(label){await until(()=>controls.every(id=>!$(id).disabled),label)}
async function poll(){const reads=w.__requestReads;$('sharedRequestsRefresh').click();await until(()=>w.__requestReads>reads,'poll');await wait(40)}
async function fresh(){const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));frame.src='/valdymas?case='+Date.now();await ready;w=frame.contentWindow;d=w.document;await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden&&w.__recognitionReads>0,'fresh owner')}
function clean(label){check(w.__unexpected.length===0&&w.__errors.length===0,label+': '+w.__unexpected.join(';')+' '+w.__errors.join(';'))}
function fastTimeouts(){const timer=w.setTimeout;w.setTimeout=(fn,ms,...args)=>timer(fn,(ms===20000||ms===90000)?50:ms,...args);return()=>{w.setTimeout=timer}}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  w=frame.contentWindow;d=w.document;await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden&&w.__recognitionReads>0,'owner ready');
  check(!!$('sharedUploadSearch')&&$('uploadActionNote').textContent.includes('OEM'),'Separate photo recognition and explicit manual-search actions are explained');
  photo();field('CB');$('sharedUpload').click();await until(()=>w.__queueWrites.length===1&&!$('sharedValuation').hidden,'recognition with hint');await idle('recognized queue unlocked');
  const first=w.__queueWrites[0],job=w.__jobs.find(item=>item.id===first.request_id);
  check(first.mode==='recognition'&&first.hint==='CB'&&job.recognition.state==='pending'&&!job.search,'Primary with a short known hint still queues recognition');
  check($('sharedName').value==='CB'&&$('sharedMarket').value===''&&$('sharedQuick').value==='','Optional hint preserves unknown prices until recognition completes');
  w.__setReady(first.request_id);await poll();await until(()=>$('sharedDescription').value.includes('Izoliuoto')&&Number($('sharedMarket').value)===40,'description and both prices');
  check(Number($('sharedQuick').value)===32&&!$('sharedCommit').disabled&&w.__approveWrites.length===0,'Recognized hint produces reviewable description and prices without automatic approval');
  photo();field('');$('sharedUploadSearch').click();await wait(30);check(w.__queueWrites.length===1&&w.__uploads.length===1&&$('sharedUploadStatus').textContent.includes('bent 3'),'Manual search requires a useful name before any photo upload');
  field('CB');$('sharedUploadSearch').click();await wait(30);check(w.__queueWrites.length===1,'Two-character hint is recognition-only, not an accepted manual search');
  field('Sepura SRG3900');$('sharedUploadSearch').click();await until(()=>w.__queueWrites.length===2&&!$('sharedValuation').hidden,'manual search');await idle('manual search unlocked');
  const manual=w.__jobs.find(item=>item.id===w.__queueWrites[1].request_id);
  check(w.__queueWrites[1].mode==='search'&&manual.search.state==='queued'&&!manual.recognition&&manual.identity.name==='Sepura SRG3900','Secondary action queues only the explicit model search');
  check($('sharedMarket').value===''&&$('sharedQuick').value===''&&$('sharedCommit').disabled,'Unreviewed manual search never invents prices or stock approval');
  for(const width of [320,390]){frame.style.width=width+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Both owner upload choices fit '+width+'px')}

  photo();field('CB');w.__queueFailOnce=true;$('sharedUpload').click();await until(()=>w.__queueWrites.length===3&&$('sharedUploadStatus').textContent.includes('prarastas'),'lost queue response');await idle('lost response unlock');
  const lost=JSON.parse(JSON.stringify(w.__queueWrites[2])),uploads=w.__uploads.length,jobs=w.__jobs.length;$('sharedUpload').click();await until(()=>w.__queueWrites.length===4&&!$('sharedValuation').hidden,'exact retry');await idle('retry unlocked');
  check(JSON.stringify(w.__queueWrites[3])===JSON.stringify(lost),'Uncertain queue retry keeps exact mode, hint, UUID and photo paths');
  check(w.__uploads.length===uploads&&w.__jobs.length===jobs,'Exact retry neither uploads photos again nor duplicates queued work');
  photo();field('CB');w.__queueFailOnce=true;$('sharedUpload').click();await until(()=>w.__queueWrites.length===5&&$('sharedUploadStatus').textContent.includes('prarastas'),'second uncertain queue');await idle('second lost unlock');
  const beforeChanged=w.__queueWrites.length,focusBefore=w.__focusReads.length,oldId=w.__queueWrites.at(-1).request_id;field('Bosch naujas modelis');$('sharedUploadSearch').click();
  await until(()=>w.__focusReads.length>=focusBefore+1&&$('sharedName').value==='CB'&&$('sharedPhoto').files.length===0,'changed intent recovery');await idle('recovery unlocked');
  check(w.__queueWrites.length===beforeChanged&&w.__focusReads.at(-1)===oldId,'Changing mode or hint after uncertain response only looks up the original request');
  check($('sharedName').value==='CB'&&w.__jobs.find(item=>item.id===oldId).mode==='recognition','Recovery never reinterprets the original recognition as a new manual search');
  photo();field('CB');w.__queueFailOnce=true;$('sharedUpload').click();await until(()=>w.__queueWrites.length===6&&$('sharedUploadStatus').textContent.includes('prarastas'),'missing recovery fixture');await idle('missing recovery unlock');
  const missingId=w.__queueWrites.at(-1).request_id;w.__hideFocus=true;field('Kitas OEM');$('sharedUploadSearch').click();await until(()=>$('sharedUploadStatus').textContent.includes('Atkurtas jo pavadinimas'),'not-yet-visible original');await idle('missing focus unlocked');
  check($('sharedHint').value==='CB'&&w.__queueWrites.length===6,'Missing focus result restores original hint and creates no new request');
  w.__hideFocus=false;$('sharedUpload').click();await until(()=>w.__queueWrites.length===7&&!$('sharedValuation').hidden,'retry original after missing focus');await idle('original retry unlock');
  check(w.__queueWrites.at(-1).request_id===missingId&&w.__queueWrites.at(-1).mode==='recognition','Original retry after missing focus still uses the immutable UUID and action');clean('Explicit modes and idempotent retries');

  await fresh();let restore=fastTimeouts();w.__honorAbort=true;w.__holdUpload=true;photo();field('CB');$('sharedUpload').click();await until(()=>w.__heldUploads.length===1,'held image request');await idle('image timeout unlock');
  check(w.__heldUploads[0].signal.aborted&&w.__queueWrites.length===0,'Image timeout aborts transport before creating queued work');
  check($('sharedPhoto').files.length===1&&$('sharedHint').value==='CB'&&$('sharedUploadStatus').textContent.length>20,'Image timeout preserves selected file and hint with a retry message');restore();w.__honorAbort=false;
  $('sharedUpload').click();await until(()=>w.__queueWrites.length===1&&!$('sharedValuation').hidden,'image retry');await idle('image retry unlock');check(w.__jobs.length===1&&w.__uploads.length===2,'Retry after image timeout queues one request');clean('Image timeout');

  await fresh();restore=fastTimeouts();w.__honorAbort=true;w.__holdQueue=true;photo();field('CB');$('sharedUpload').click();await until(()=>w.__heldQueues.length===1,'held queue request');await idle('queue timeout unlock');
  const timed=w.__queueWrites[0],timedUploads=w.__uploads.length;
  check(w.__heldQueues[0].signal.aborted&&controls.every(id=>!$(id).disabled),'Queue timeout aborts and releases every upload control');
  restore();w.__honorAbort=false;$('sharedUpload').click();await until(()=>w.__queueWrites.length===2&&!$('sharedValuation').hidden,'queue timeout exact retry');await idle('queue retry unlocked');
  check(w.__queueWrites[1].request_id===timed.request_id&&JSON.stringify(w.__queueWrites[1])===JSON.stringify(timed)&&w.__jobs.length===1&&w.__uploads.length===timedUploads,'Queue timeout retry preserves UUID, mode, hint and uploaded photos without duplicate work');clean('Queue timeout');

  await fresh();restore=fastTimeouts();w.__holdQueueBody=true;photo();field('CB');$('sharedUpload').click();await until(()=>w.__heldQueueBodies.length===1,'response headers without JSON body');await idle('body timeout unlock');
  const bodyAttempt=w.__queueWrites[0],lateBody=w.__heldQueueBodies[0];check(lateBody.signal.aborted&&$('sharedUploadStatus').textContent.includes('Ryšys užtruko'),'Timeout also covers an unfinished JSON response body');restore();$('sharedUpload').click();await until(()=>w.__queueWrites.length===2&&!$('sharedValuation').hidden,'body timeout retry');await idle('body retry unlocked');
  check(w.__queueWrites[1].request_id===bodyAttempt.request_id&&w.__jobs.length===1&&w.__uploads.length===1,'Lost JSON body retains exact idempotent queue retry');lateBody.resolve();await wait(60);check(controls.every(id=>!$(id).disabled)&&$('sharedName').value==='CB','Late JSON from timed-out request cannot overwrite or relock the recovered draft');clean('JSON body timeout');

  await fresh();photo();field('CB');w.__queueFailOnce=true;$('sharedUpload').click();await until(()=>w.__queueWrites.length===1&&$('sharedUploadStatus').textContent.includes('prarastas'),'focus timeout setup');await idle('focus setup unlocked');
  restore=fastTimeouts();w.__honorAbort=true;w.__holdFocus=true;field('Pakeistas modelis');$('sharedUploadSearch').click();await until(()=>w.__heldFocus.length===1,'held focus request');await idle('focus timeout unlocked');
  check(w.__heldFocus[0].signal.aborted&&w.__queueWrites.length===1&&$('sharedUploadStatus').textContent.includes('Naujas įkėlimas nepradėtas'),'Recovery timeout unlocks controls and does not queue a different intent');restore();w.__honorAbort=false;$('sharedUploadSearch').click();await until(()=>$('sharedName').value==='CB'&&$('sharedPhoto').files.length===0,'focus recovery retry');await idle('focus retry unlock');check(w.__queueWrites.length===1,'Recovery retry remains read-only');clean('Focus timeout');

  await fresh();photo();field('CB');w.__holdQueue=true;$('sharedUpload').click();await until(()=>w.__heldQueues.length===1,'old session queue');const older=w.__heldQueues[0];
  check(controls.every(id=>$(id).disabled),'Pending upload locks photo, hint and both action buttons');$('sharedUpload').click();$('sharedUploadSearch').click();check(w.__queueWrites.length===1,'Repeated primary or secondary taps cannot duplicate pending work');
  d.querySelector('[data-admin-page="settings"]').click();$('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'logout during queue');check(older.signal.aborted&&$('sharedPreview').hidden&&!$('sharedPreview').hasAttribute('src'),'Logout aborts transport and clears uploaded preview');
  $('sharedPassword').value='synthetic-fixture-login';$('sharedLogin').requestSubmit();await until(()=>!$('sharedAdmin').hidden,'new login');photo();field('Naujas testinis modelis');w.__holdQueue=true;$('sharedUpload').click();await until(()=>w.__heldQueues.length===2,'new session queue');
  older.resolve();await wait(60);check(controls.every(id=>$(id).disabled)&&$('sharedHint').value==='Naujas testinis modelis','Old delayed response and finally cannot enable controls or replace a new session attempt');
  w.__heldQueues[1].resolve();await idle('new session own completion');check($('sharedName').value==='Naujas testinis modelis'&&w.__queueWrites.length===2&&w.__jobs.length===2,'Only the new operation unlocks and opens its own draft');
  check(w.__approveWrites.length===0&&w.__items.length===0,'Upload action tests never approve inventory');clean('Session generation and busy token');

  await fresh();const decode=w.createImageBitmap.bind(w);w.__resolveDecode=null;w.createImageBitmap=async(...args)=>{const bitmap=await decode(...args);await new Promise(resolve=>w.__resolveDecode=resolve);return bitmap};photo();field('CB');$('sharedUpload').click();await until(()=>!!w.__resolveDecode,'slow non-abortable image decode');
  d.querySelector('[data-admin-page="settings"]').click();$('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'logout during decode');w.createImageBitmap=decode;$('sharedPassword').value='synthetic-fixture-login';$('sharedLogin').requestSubmit();await until(()=>!$('sharedAdmin').hidden,'new login after decode');photo();field('Naujas po dekodavimo');w.__holdQueue=true;$('sharedUpload').click();await until(()=>w.__heldQueues.length===1,'new operation while old decoder waits');
  w.__resolveDecode();await wait(70);check(controls.every(id=>$(id).disabled)&&$('sharedHint').value==='Naujas po dekodavimo','Late decoder finally cannot unlock a later upload operation');check(w.__uploads.length===1&&w.__queueWrites.length===1,'Old decoded photo cannot upload or queue after logout');w.__heldQueues[0].resolve();await idle('new decoder-session completion');check($('sharedName').value==='Naujas po dekodavimo','Only the current decoded file becomes the visible draft');clean('Late decoder finally');
  result.textContent='PASS '+checks+' upload browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>""".replace("FIXTURE_PNG", json.dumps(PNG))


@contextmanager
def browser_profile():
    """Chrome helpers can finish writing after the main process exits."""
    profile = tempfile.mkdtemp(prefix="autovalta-browser-")
    try:
        yield profile
    finally:
        # Retry only temporary cleanup races, never hide persistent failures.
        for attempt in range(10):
            try:
                shutil.rmtree(profile)
                break
            except FileNotFoundError:
                if not os.path.exists(profile):
                    break
                if attempt == 9:
                    raise
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EBUSY) or attempt == 9:
                    raise
            time.sleep(0.2)


@contextmanager
def fixture_server(report=None):
    source = (ROOT / "auto_parts.html").read_text(encoding="utf-8")
    page = source.replace('<script type="module">', MOCK + '<script type="module">', 1).encode()
    logo = (ROOT / "autovalta-logo.png").read_bytes()
    photo = base64.b64decode(PNG)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != '/test-result' or report is None:
                self.send_error(404)
                return
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192:
                self.send_error(400)
                return
            report['result'] = self.rfile.read(length).decode('utf-8', 'replace')
            self.send_response(204)
            self.end_headers()
            report['event'].set()

        def do_GET(self):
            if self.path == "/test-recognition":
                content, kind = PARENT.encode(), "text/html; charset=utf-8"
            elif self.path == "/test-upload-actions":
                content, kind = UPLOAD_PARENT.encode(), "text/html; charset=utf-8"
            elif self.path.startswith("/valdymas"):
                content, kind = page, "text/html; charset=utf-8"
            elif self.path == "/autovalta-logo.png":
                content, kind = logo, "image/png"
            elif self.path.startswith('/autovalta-logo.webp?'):
                from auto_parts_image_delivery import logo_response
                kind, content = logo_response(self.path.partition('?')[2])
            elif self.path == PHOTO:
                content, kind = photo, "image/png"
            elif self.path in ("/auto_parts_notifications.js", "/auto_parts_notifications_sw.js"):
                content, kind = (ROOT / self.path[1:]).read_bytes(), "application/javascript; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class RecognitionUITests(unittest.TestCase):
    def test_browser_profile_retries_transient_cleanup_race(self):
        remove = shutil.rmtree
        calls = []

        def transient(path):
            calls.append(path)
            if len(calls) == 1:
                raise OSError(errno.ENOTEMPTY, "simulated browser shutdown race")
            return remove(path)

        with mock.patch.object(shutil, "rmtree", side_effect=transient), mock.patch.object(time, "sleep"):
            with browser_profile() as profile:
                self.assertTrue(os.path.isdir(profile))
        self.assertEqual(len(calls), 2)
        self.assertFalse(os.path.exists(profile))

    def test_browser_profile_does_not_hide_unrelated_cleanup_failure(self):
        profile = tempfile.mkdtemp()
        try:
            with mock.patch.object(tempfile, "mkdtemp", return_value=profile), mock.patch.object(shutil, "rmtree", side_effect=PermissionError(errno.EACCES, "simulated permission error")):
                with self.assertRaises(PermissionError):
                    with browser_profile():
                        pass
        finally:
            shutil.rmtree(profile)

    @unittest.skipUnless(NODE, "Node unavailable")
    def test_recognition_fixture_syntax(self):
        with tempfile.TemporaryDirectory() as temp:
            for name, source in (("mock", MOCK), ("parent", PARENT), ("upload", UPLOAD_PARENT)):
                with self.subTest(script=name):
                    path = pathlib.Path(temp) / (name + ".js")
                    path.write_text(re.search(r"<script>(.*?)</script>", source, re.S).group(1), encoding="utf-8")
                    run = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=10)
                    self.assertEqual(run.returncode, 0, run.stderr)

    def run_browser(self, path, label, minimum):
        # Real FileReader/image decoder operations run on browser I/O threads.
        # Virtual time can exhaust a JS polling deadline before they finish.
        # Use a real-time completion signal from the isolated parent page.
        report = {"event": threading.Event()}
        with fixture_server(report) as base, browser_profile() as profile, tempfile.TemporaryFile() as logs:
            browser = subprocess.Popen([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--window-size=1600,1300", base + path,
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
            self.assertRegex(result, r"^PASS \d+ " + label + r" browser assertions$", result)
            self.assertGreaterEqual(int(result.split()[1]), minimum)
            print(result, flush=True)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_photo_recognition_edit_and_explicit_approval_in_browser(self):
        self.run_browser("/test-recognition", "recognition", 58)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_explicit_upload_modes_retries_and_session_races_in_browser(self):
        self.run_browser("/test-upload-actions", "upload", 30)

    @unittest.skipUnless(CHROME and os.getenv("AUTOVALTA_SCREENSHOT_DIR"), "Screenshots requested separately")
    def test_capture_ready_recognition_mobile(self):
        target = pathlib.Path(os.environ["AUTOVALTA_SCREENSHOT_DIR"]).resolve()
        target.mkdir(parents=True, exist_ok=True)
        output = target / "recognition-ready-mobile.png"
        with fixture_server() as base, browser_profile() as profile:
            run = subprocess.run([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--hide-scrollbars", "--window-size=390,2800", "--virtual-time-budget=4000",
                "--screenshot=" + str(output), base + "/valdymas?fixture=ready",
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            self.assertTrue(output.exists() and output.stat().st_size > 1000)


if __name__ == "__main__":
    unittest.main()
