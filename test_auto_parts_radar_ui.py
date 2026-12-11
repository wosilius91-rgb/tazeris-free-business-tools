"""Private disconnected radar UI: synthetic data only, no Facebook requests."""
import http.server
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import unittest
from contextlib import contextmanager
from urllib.parse import urlparse

from test_auto_parts_admin import CHROME, MOCK as OWNER_MOCK, NODE, ROOT
from test_auto_parts_recognition_ui import browser_profile


RADAR_MOCK = r'''<script>
(()=>{
 const fallback=window.fetch,clone=value=>JSON.parse(JSON.stringify(value));
 const response=(value,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
 window.__radarCalls=[];window.__radarWrites=[];window.__radarHolds=[];window.__radarPermissionCalls=0;window.__radarExternal=[];
 window.__radarState={connection:'disconnected',monitoring:false,can_enable:false,notifications_active:false,max_groups:500,revision:1,settings:{include:[],exclude:[],locations:[],min_price:null,max_price:null,unknown_price:'include',unknown_location:'include',notifications:false},groups:[],counts:{all:0,new:0,seen:0,contacted:0,dismissed:0,sold:0},last_checked_at:null};
 window.__radarItems=[];
 window.__seedRadarGroups=(count=500)=>{window.__radarState.groups=Array.from({length:count},(_,index)=>({id:'44444444-4444-4444-8444-'+String(index+1).padStart(12,'0'),name:index===499?'ŠVĖKŠNOS ŪKININKŲ ĮRANGA':index===1?'Ilga testinė grupė '+ 'Č'.repeat(100):'Testinė grupė '+String(index+1).padStart(3,'0'),url:'https://www.facebook.com/groups/synthetic-'+String(index+1).padStart(3,'0')+'/',enabled:true,revision:1}))};
 if(window.Notification)Notification.requestPermission=async()=>{window.__radarPermissionCalls++;return 'denied'};
 const nativeTimeout=window.setTimeout.bind(window);window.setTimeout=(fn,ms,...args)=>nativeTimeout(fn,window.__radarFastTimeout&&ms===20000?120:ms,...args);
 const qualifies=item=>['new','seen','contacted'].includes(item.status)&&item.price!=null&&item.price<=(window.__radarState.settings.max_price??1000)&&item.assessment?.verification==='owner_reported'&&item.assessment.purchase===item.price&&item.assessment.review_confirmed===true&&item.assessment.gross_difference>=100;
 function state(){const s=clone(window.__radarState);s.opportunity_budget=s.settings.max_price??1000;s.counts={all:window.__radarItems.filter(item=>item.status!=='sold').length,opportunities:window.__radarItems.filter(qualifies).length,new:0,seen:0,contacted:0,dismissed:0,sold:0};for(const item of window.__radarItems)s.counts[item.status]++;return s}
 window.__seedRadar=()=>{
  const group={id:'11111111-1111-4111-8111-111111111111',name:'Testinė grupė <img src=x onerror=alert(1)>',url:'https://www.facebook.com/groups/synthetic/',enabled:true,revision:1};
  window.__radarItems=Array.from({length:30},(_,index)=>({id:'22222222-2222-4222-8222-'+String(index+1).padStart(12,'0'),revision:1,status:'new',title:index===29?'Paskutinis testinis radijo skelbimas':'Testinis skelbimas '+(index+1),text:index===0?'Žinutė <img src=x onerror=alert(1)>':('Sintetinis tekstas. '.repeat(index===2?40:1)),url:index===0?'javascript:alert(1)':index===1?'https://facebook.com.invalid.example/groups/synthetic/posts/2/':'https://m.facebook.com/groups/synthetic/permalink/'+(index+1)+'/?tracking=private',group,price:index%2===0?null:12.50,location:index%2===0?'':'Testinė vietovė',currency:'EUR',published_at:null,first_seen_at:'2026-12-05T10:00:00+00:00',updated_at:'2026-12-05T10:00:00+00:00'}));
 };
 window.fetch=async (url,options={})=>{
  const path=new URL(url,location.origin),method=options.method||'GET';
  if(path.origin!==location.origin){window.__radarExternal.push(path.href);throw Error('External requests forbidden in radar fixture')}
  if(path.pathname==='/api/login'&&method==='POST'){window.__session=true;return response({ok:true})}
  if(!path.pathname.startsWith('/api/radar/'))return fallback(url,options);
  const key=method+' '+path.pathname.slice('/api/radar/'.length),data=options.body?JSON.parse(options.body):null;
  window.__radarCalls.push({url:path.href,key,data,signal:options.signal});if(method==='POST')window.__radarWrites.push({key,data:clone(data)});
  if(!window.__session)return response({error:'Prisijunkite.'},401);
  if(window.__radarFail===key){window.__radarFail=null;const code=window.__radarFailCode||503;if(code===401)window.__session=false;return response({error:code===409?'Duomenys pakeisti kitame lange.':'Testinis ryšio sutrikimas.'},code)}
  let value,code=200;
  if(key==='GET state')value=state();
  else if(key==='GET items'){
   const q=(path.searchParams.get('q')||'').toLocaleLowerCase('lt'),status=path.searchParams.get('status')||'all',cursor=path.searchParams.get('cursor');
   const all=window.__radarItems.filter(item=>(status==='all'?item.status!=='sold':status==='opportunities'?qualifies(item):item.status===status)&&(!q||[item.title,item.text,item.location,item.group.name].some(v=>v.toLocaleLowerCase('lt').includes(q))));
   if(path.searchParams.get('order')==='price')all.sort((a,b)=>(a.price??1000001)-(b.price??1000001));
   const offset=cursor?Number(cursor.replace('cursor-','')):0;if(!Number.isInteger(offset)||offset<0)return response({error:'Atnaujinkite sąrašą.'},400);
   value={items:clone(all.slice(offset,offset+24)),total:all.length,has_more:all.length>offset+24,next_cursor:all.length>offset+24?'cursor-'+(offset+24):null};
  }else if(key==='POST settings'){
   if(data.revision!==window.__radarState.revision)return response({error:'Nustatymai pasikeitė.'},409);
   window.__radarState.settings=clone(data.settings);window.__radarState.revision++;value=state();
  }else if(key==='POST groups'){
   const existing=window.__radarState.groups.find(group=>group.id===data.id);
   if(existing){if(existing.name!==data.name||existing.url!==data.url||existing.enabled!==data.enabled)return response({error:'Šis veiksmas jau atliktas su kitais duomenimis.'},409);value=state()}
   else{if(data.revision!==window.__radarState.revision)return response({error:'Grupės pasikeitė.'},409);if(window.__radarState.groups.length>=window.__radarState.max_groups)return response({error:'Pasiekta grupių riba.'},400);window.__radarState.groups.push({id:data.id,name:data.name,url:data.url,enabled:data.enabled,revision:1});window.__radarState.revision++;value=state();code=201}
  }else if(/^POST groups\/[a-f0-9-]{36}(\/delete)?$/.test(key)){
   if(data.revision!==window.__radarState.revision)return response({error:'Grupės pasikeitė.'},409);
   const id=path.pathname.split('/')[4],group=window.__radarState.groups.find(group=>group.id===id);if(!group)return response({error:'Grupė nerasta.'},404);
   if(path.pathname.endsWith('/delete'))window.__radarState.groups=window.__radarState.groups.filter(group=>group.id!==id);
   else{Object.assign(group,{name:data.name,url:data.url,enabled:data.enabled});group.revision++}
   window.__radarState.revision++;value=state();
  }else if(key==='POST portal'){
   const existing=window.__radarItems.find(item=>item.url===data.url);
   const item=existing||{id:'55555555-5555-4555-8555-555555555555',status:'new',revision:1,first_seen_at:'2026-12-09T08:00:00+00:00',updated_at:'2026-12-09T08:00:00+00:00',published_at:null,group:{id:null,name:'Autoplius.lt',url:data.url}};
   Object.assign(item,data);if(!existing)window.__radarItems.push(item);
   value={accepted:true,duplicate:!!existing,item:clone(item)};
  }else if(/^POST items\/[a-f0-9-]{36}\/assessment$/.test(key)){
   const item=window.__radarItems.find(item=>item.id===path.pathname.split('/')[4]);if(!item)return response({error:'Skelbimas nerastas.'},404);
   if(item.revision!==data.revision)return response({error:'Skelbimo būsena pasikeitė.'},409);
   const spread=Math.round((data.target_resale-item.price)*100)/100;
   item.assessment={purchase:item.price,resale:data.resale,target_resale:data.target_resale,expenses:item.assessment?.expenses??null,gross_difference:spread,minimum_sale_price:item.price+100,max_purchase_price:data.review_confirmed&&data.target_resale>=100?data.target_resale-100:null,target_met:data.review_confirmed&&spread>=100,review_confirmed:data.review_confirmed,evidence_type:data.evidence_type,evidence:data.evidence,verification:'owner_reported'};
   item.revision++;value={item:clone(item)};
  }else if(/^POST items\/[a-f0-9-]{36}$/.test(key)){
   const item=window.__radarItems.find(item=>item.id===path.pathname.split('/').pop());if(!item)return response({error:'Skelbimas nerastas.'},404);
   if(item.revision!==data.revision)return response({error:'Skelbimo būsena pasikeitė. Atnaujinkite sąrašą.'},409);
   item.status=data.status;item.revision++;value={item:clone(item)};
  }else{window.__unexpected.push(key);throw Error('Unexpected radar API '+key)}
  value=clone(value);
  if(window.__radarLostReply===key){window.__radarLostReply=null;return response({error:'Testinis prarastas atsakymas. Pakartokite veiksmą.'},503)}
  if(window.__radarHold===key){window.__radarHold=null;await new Promise(resolve=>window.__radarHolds.push({resolve,signal:options.signal,key}))}
  const reply=response(value,code);
  if(window.__radarHoldBody===key){window.__radarHoldBody=null;reply.json=async()=>{await new Promise(resolve=>window.__radarHolds.push({resolve,signal:options.signal,key}));return value}}
  return reply;
 };
 if(new URLSearchParams(location.search).get('fixture')==='groups500')window.__seedRadarGroups();
 if(new URLSearchParams(location.search).get('fixture')==='prepared'){
  window.__radarState.groups=[{id:'33333333-3333-4333-8333-333333333333',name:'Testinė automobilių grupė',url:'https://www.facebook.com/groups/synthetic/',enabled:true,revision:1}];
  window.__radarState.settings.include=['Automobiliai','Dalys'];window.__radarState.settings.locations=['Testinė vietovė'];window.__radarState.settings.max_price=1000;
 }
})();
</script>'''

PARENT = r'''<!doctype html><meta charset="utf-8"><title>AUTOVALTA isolated disconnected radar</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1200px;border:0}</style>
<div id="result">RUNNING</div><iframe id="workspace" src="/valdymas"></iframe>
<script>
const frame=document.getElementById('workspace'),result=document.getElementById('result');let started=false,checks=0;
function check(ok,label){if(!ok)throw Error(label);checks++}
function wait(ms){return new Promise(resolve=>setTimeout(resolve,ms))}
async function until(fn,label='radar state'){for(let i=0;i<150;i++){if(fn())return;await wait(20)}throw Error('Timed out: '+label)}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  let w=frame.contentWindow,d=w.document,$=id=>d.getElementById(id);
  const field=(id,value,event='input')=>{$(id).value=value;$(id).dispatchEvent(new w.Event(event,{bubbles:true}))};
  const tab=status=>d.querySelector('[data-radar-status="'+status+'"]').click();
  const cards=()=>$('radarList').querySelectorAll('article');
  const ready=()=>!$('radarSettingsFields').disabled&&!$('radarRefresh').disabled;
  await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden&&$('stockEmpty'),'owner initialization');
  check(w.__radarCalls.length===0,'Other owner panels do not load radar');
  d.querySelector('[data-admin-page="radar"]').click();
  await until(()=>ready()&&$('radarList').textContent.includes('Gautų skelbimų dar nėra'),'empty radar');
  check(!$('radarPanel').hidden&&d.querySelectorAll('[data-admin-panel]:not([hidden])').length===1,'Only radar panel shown');
  check($('radarConnection').textContent==='Facebook neprijungtas'&&$('radarMonitoring').textContent==='Stebėjimas išjungtas','Truthful disconnected and off state');
  check($('radarStart').disabled&&!$('radarNotifications').checked,'Monitoring disabled and future notification preference off');
  check(cards().length===0&&$('radarGroups').textContent.includes('dar nepridėta'),'No invented listings or groups');
  check($('radarPage').textContent==='Rodoma 0 iš 0'&&$('radarMore').hidden,'Real zero count and no false next page');
  check(!d.querySelector('#radarPanel input[type=password]'),'No Facebook password collection');
  check($('radarStartNote').textContent.includes('ryšys dar neparuoštas')&&$('radarLastChecked').textContent.includes('dar netikrintos'),'Disabled launch and no prior checks explained');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Empty radar fits '+size);for(const id of ['radarStart','radarSettingsSave','radarGroupSave'])check($(id).getBoundingClientRect().height>=44,'Tap target '+id+' '+size)}
  frame.style.width='390px';
  field('radarMinPrice','40');field('radarMaxPrice','20');$('radarSettingsForm').requestSubmit();
  check(w.__radarWrites.length===0&&$('radarSettingsStatus').textContent.includes('negali būti didesnė'),'Invalid price interval blocked before API');
  field('radarMinPrice','');field('radarMaxPrice','');field('radarInclude',Array(21).fill('testas').join('\n'));$('radarSettingsForm').requestSubmit();
  check(w.__radarWrites.length===0&&$('radarSettingsStatus').textContent.includes('20 eilučių'),'Phrase list bound checked');
  field('radarInclude','CB\nŠlanga');field('radarExclude','ieškau\nrezervuota');field('radarLocations','Klaipėda\nŠvėkšna');field('radarMinPrice','0');field('radarMaxPrice','100,50');field('radarUnknownPrice','exclude','change');field('radarUnknownLocation','include','change');$('radarNotifications').checked=true;$('radarSettingsForm').requestSubmit();
  await until(()=>$('radarSettingsStatus').textContent.includes('Taisyklės išsaugotos'),'settings saved');
  const saved=w.__radarWrites.at(-1).data;
  check(saved.revision===1&&saved.settings.include.join('|')==='CB|Šlanga'&&saved.settings.locations.length===2,'All future rules saved using revision');
  check(saved.settings.min_price===0&&saved.settings.max_price===100.5&&saved.settings.unknown_price==='exclude','Decimal EUR and unknown-price preference saved');
  check(saved.settings.notifications===true&&w.__radarState.monitoring===false&&w.__radarPermissionCalls===0,'Saving notification preference neither activates nor prompts');
  field('radarInclude','Neišsaugota frazė');
  field('radarGroupName','Testinė <img src=x onerror=alert(1)> grupė');field('radarGroupUrl','https://facebook.com.invalid.example/groups/test/');$('radarGroupForm').requestSubmit();
  check(w.__radarState.groups.length===0&&$('radarGroupStatus').textContent.includes('tiesioginę'),'Lookalike Facebook domain rejected');
  field('radarGroupUrl','https://m.facebook.com/groups/synthetic/?tracking=private');$('radarGroupForm').requestSubmit();
  await until(()=>w.__radarState.groups.length===1&&$('radarGroupStatus').textContent.includes('išsaugota'),'group add');
  check(w.__radarState.groups[0].url==='https://www.facebook.com/groups/synthetic/','Group URL safely canonicalized without tracking');
  check($('radarInclude').value==='Neišsaugota frazė','Group save preserves unsaved rule edits');
  check(!$('radarGroups').querySelector('img')&&$('radarGroups').textContent.includes('<img src=x'),'Group name rendered as text');
  const groupLink=$('radarGroups').querySelector('a');check(groupLink.rel==='noopener noreferrer'&&groupLink.target==='_blank','Group link opens safely');
  $('radarGroups').querySelector('button').click();await wait(10);check($('radarGroupCancel').hidden===false&&$('radarGroupName').value.includes('Testinė'),'Group edit opens existing values');
  field('radarGroupName','Pakeista testinė grupė');$('radarGroupEnabled').checked=false;$('radarGroupForm').requestSubmit();
  await until(()=>w.__radarState.groups[0].name==='Pakeista testinė grupė'&&ready(),'group edit');
  check(w.__radarState.groups[0].enabled===false&&$('radarGroups').textContent.includes('Neįtraukta'),'Group enable is saved future preference');
  $('radarGroups').querySelectorAll('.radar-actions button')[1].click();check(!$('radarGroups').querySelector('.radar-confirm').hidden,'Group deletion requires explicit confirmation');
  $('radarGroups').querySelector('.radar-confirm button:last-child').click();check(w.__radarState.groups.length===1,'Group deletion cancelled without write');
  $('radarGroups').querySelectorAll('.radar-actions button')[1].click();$('radarGroups').querySelector('.radar-confirm button').click();
  await until(()=>w.__radarState.groups.length===0&&ready(),'group remove');check($('radarGroups').textContent.includes('dar nepridėta'),'Confirmed group removal persisted');
  field('radarGroupName','Vienkartinė grupė');field('radarGroupUrl','https://www.facebook.com/groups/another/');w.__radarLostReply='POST groups';$('radarGroupForm').requestSubmit();
  await until(()=>$('radarGroupStatus').textContent.includes('prarastas')&&ready(),'lost group reply');
  const unknown=w.__radarWrites.at(-1).data;$('radarGroupForm').requestSubmit();await until(()=>$('radarGroupStatus').textContent.includes('išsaugota')&&ready(),'group retry');
  check(w.__radarState.groups.length===1&&w.__radarWrites.at(-1).data.id===unknown.id,'Uncertain group save retries same id without duplication');
  field('radarGroupName','Dar viena testinė grupė');field('radarGroupUrl','https://www.facebook.com/groups/concurrent/');w.__radarLostReply='POST groups';$('radarGroupForm').requestSubmit();
  await until(()=>$('radarGroupStatus').textContent.includes('prarastas')&&ready(),'lost group reply before cross-tab change');
  w.__radarState.revision++;w.__radarState.settings.include=['Po kito lango pakeitimo'];$('radarGroupForm').requestSubmit();await until(()=>!$('radarConflict').hidden&&ready(),'idempotent retry with newer settings');
  check(w.__radarState.groups.length===2&&$('radarInclude').value==='Neišsaugota frazė'&&$('radarSettingsSave').disabled,'Idempotent group retry cannot silently adopt external settings revision');
  $('radarReload').click();await until(()=>ready()&&$('radarInclude').value==='Po kito lango pakeitimo','explicit reload after idempotent retry');field('radarInclude','Neišsaugota frazė');
  w.__radarState.revision++;w.__radarState.settings.include=['Kito lango frazė'];$('radarSettingsForm').requestSubmit();
  await until(()=>!$('radarConflict').hidden,'settings conflict');
  check($('radarInclude').value==='Neišsaugota frazė'&&$('radarSettingsSave').disabled,'409 preserves entered rules and blocks stale save');
  $('radarReload').click();await until(()=>ready()&&$('radarInclude').value==='Kito lango frazė','explicit latest reload');check($('radarConflict').hidden,'Explicit reload adopts new baseline');
  check($('radarSort').value==='price','Cheapest order is the owner default');
  w.__seedRadar();$('radarRefresh').click();await until(()=>cards().length===24&&ready(),'price page');
  check(cards()[0].textContent.includes('12.50 €')&&!cards()[0].textContent.includes('Kaina nenurodyta'),'Known prices precede unknown prices');
  field('radarSort','recent','change');await until(()=>cards().length===24&&ready(),'recent page');
  const first=cards()[0];check($('radarPage').textContent==='Rodoma 24 iš 30'&&!$('radarMore').hidden,'Only 24 of 30 rendered initially');
  check(d.querySelector('[data-radar-status="all"]').textContent.includes('30'),'Manual refresh updates actual state counts');
  check(first.textContent.includes('<img src=x')&&!first.querySelector('img'),'Listing and group text cannot create HTML');
  check(!first.querySelector('a')&&!cards()[1].querySelector('a'),'Unsafe original links rejected');
  const link=cards()[2].querySelector('a');check(link.href==='https://www.facebook.com/groups/synthetic/permalink/3/'&&link.rel==='noopener noreferrer','Allowed original opens safely without tracking');
  check(first.textContent.includes('Kaina nenurodyta')&&first.textContent.includes('Vietovė nenurodyta'),'Unknown details remain truthful');
  check(cards()[2].querySelector('details').textContent.includes('Visas skelbimo tekstas'),'Long original text can be expanded');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Populated radar fits '+size)}
  w.__radarFail='GET items';w.__radarFailCode=503;$('radarMore').click();await until(()=>$('radarFeedStatus').textContent.includes('sutrikimas')&&!$('radarRefresh').disabled,'next page failure');
  check(cards().length===24&&cards()[0]===first&&!$('radarFeedRetry').hidden,'Next page failure keeps existing cards');
  $('radarFeedRetry').click();await until(()=>cards().length===30&&!$('radarRefresh').disabled,'next page retry');check(cards()[0]===first&&$('radarMore').hidden,'Append preserves original DOM and stops at end');
  field('radarSearch','Paskutinis');await until(()=>cards().length===1&&!$('radarRefresh').disabled,'global search');
  check(cards()[0].textContent.includes('Paskutinis testinis')&&new URL(w.__radarCalls.filter(x=>x.key==='GET items').at(-1).url).searchParams.get('q')==='Paskutinis','Search reaches beyond first page on server');
  w.__radarHold='GET items';field('radarSearch','Testinis');await until(()=>w.__radarHolds.length===1,'held old search');
  const staleSearch=w.__radarHolds.shift();field('radarSearch','Paskutinis');await until(()=>cards().length===1&&!$('radarRefresh').disabled,'newer search');staleSearch.resolve();await wait(50);
  check(staleSearch.signal.aborted&&cards().length===1&&cards()[0].textContent.includes('Paskutinis'),'Late aborted search cannot replace newer query');
  field('radarSearch','');await until(()=>cards().length===24&&ready(),'clear search');
  const itemId=cards()[0].dataset.radarId,button=status=>cards()[0].querySelector('[data-radar-item-status="'+status+'"]');
  button('seen').click();button('seen').click();await until(()=>w.__radarItems[0].status==='seen'&&ready(),'seen status');
  check(w.__radarWrites.filter(x=>x.key==='POST items/'+itemId).length===1,'Repeated status clicks create one mutation');
  check(d.querySelector('[data-radar-status="seen"]').textContent.includes('1'),'Status mutation updates counts');
  tab('seen');await until(()=>cards().length===1&&ready(),'status filter');check(cards()[0].dataset.radarId===itemId,'Status filter uses server records');
  button('contacted').click();await until(()=>w.__radarItems[0].status==='contacted'&&cards().length===0&&ready(),'contacted');check($('radarList').textContent.includes('pagal šiuos filtrus'),'Changed item leaves previous status filter');
  tab('contacted');await until(()=>cards().length===1&&ready(),'contacted filter');button('dismissed').click();await until(()=>w.__radarItems[0].status==='dismissed'&&ready(),'dismissed');
  tab('dismissed');await until(()=>cards().length===1&&ready(),'dismissed filter');button('new').click();await until(()=>w.__radarItems[0].status==='new'&&ready(),'restore new');check(cards().length===0,'Dismissed item can explicitly return to new');
  tab('all');await until(()=>cards().length>0&&ready(),'all before sold');button('sold').click();await until(()=>w.__radarItems.some(item=>item.status==='sold')&&ready(),'sold archive');check(!Array.from(cards()).some(card=>card.textContent.includes('Parduoti (patvirtinta)')),'Sold listing excluded from default feed');
  tab('sold');await until(()=>cards().length===1&&ready(),'sold filter');button('new').click();await until(()=>cards().length===0&&ready(),'explicit restore sold');tab('all');await until(()=>cards().length>0&&ready(),'restored all');
  tab('all');await until(()=>cards().length===24&&ready(),'all again');
  w.__radarItems[0].revision++;button('seen').click();await until(()=>$('radarFeedStatus').textContent.includes('pasikeitė')&&ready(),'item conflict');
  check($('radarConflict').hidden&&!$('radarFeedRetry').hidden,'Item409 offers feed refresh without discarding settings');$('radarFeedRetry').click();await until(()=>ready()&&cards().length===24,'item conflict refresh');
  field('radarInclude','Mano neišsaugota');w.__radarState.revision++;w.__radarState.settings.include=['Dar naujesnė kito lango'];button('seen').click();
  await until(()=>!$('radarConflict').hidden&&ready(),'background config change');
  const writesBefore=w.__radarWrites.length;$('radarSettingsForm').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
  check($('radarInclude').value==='Mano neišsaugota'&&$('radarSettingsSave').disabled&&w.__radarWrites.length===writesBefore,'Background counts refresh cannot advance dirty settings revision silently');
  $('radarReload').click();await until(()=>ready()&&$('radarInclude').value==='Dar naujesnė kito lango','reload cross-tab baseline');
  w.__radarFastTimeout=true;w.__radarHoldBody='POST settings';field('radarInclude','Išsaugota per lėtą ryšį');$('radarSettingsForm').requestSubmit();await until(()=>w.__radarHolds.length===1,'held JSON');
  const timed=w.__radarHolds.shift();check($('radarSettingsFields').disabled&&$('radarGroupFields').disabled,'Pending mutation locks both shared revision forms');
  await until(()=>$('radarSettingsStatus').textContent.includes('užtruko per ilgai')&&ready(),'bounded JSON timeout');check(timed.signal.aborted&&$('radarInclude').value==='Išsaugota per lėtą ryšį','Timeout unlocks controls and preserves edits');
  w.__radarFastTimeout=false;timed.resolve();await wait(30);$('radarSettingsForm').requestSubmit();await until(()=>!$('radarConflict').hidden,'uncertain save revision safety');check($('radarInclude').value==='Išsaugota per lėtą ryšį','Uncertain settings write cannot silently overwrite later revision');
  $('radarReload').click();await until(()=>ready()&&$('radarConflict').hidden,'post-timeout reload');
  w.__radarHold='GET items';$('radarRefresh').click();await until(()=>w.__radarHolds.length===1,'old session read');const oldRead=w.__radarHolds.shift();
  $('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'logout');
  check(oldRead.signal.aborted&&cards().length===0&&$('radarInclude').value===''&&$('radarGroups').children.length===0,'Logout aborts and clears all private radar content');
  // The current private section is now reflected in the URL, so re-login
  // resumes radar immediately. Hold the new session request before login.
  w.__radarItems=[];w.__radarHold='GET state';
  $('sharedPassword').value='synthetic';$('sharedLogin').requestSubmit();await until(()=>!$('sharedAdmin').hidden,'new session');
  await until(()=>w.__radarHolds.length===1,'new session load');const newRead=w.__radarHolds.shift();oldRead.resolve();await wait(30);
  check($('radarSettingsFields').disabled&&cards().length===0,'Old request finally cannot unlock a new session load or restore listings');
  newRead.resolve();await until(()=>ready(),'new session radar ready');
  $('radarProviderSetup').open=true;
  const providerLinks=Array.from($('radarProviderSetup').querySelectorAll('a'));
  check(providerLinks.length===3&&providerLinks.every(a=>a.rel==='noopener noreferrer'&&a.target==='_blank')&&providerLinks[0].href==='https://radaras.ai/auto-verslui'&&providerLinks[1].href==='https://autoplius.lt/informacija/sprendimai-verslui'&&providerLinks[2].href==='https://play.google.com/store/apps/details?id=lt.plius.auto','Official onboarding links do not activate providers');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Provider onboarding fits '+size)}
  $('radarOpenImport').click();check($('radarPortalEditor').open&&!$('radarPortalFields').disabled&&d.activeElement===$('radarPortalUrl'),'Mobile direct import opens and focuses without a saved group');
  $('radarProviderSetup').open=false;
  const portalWrites=w.__radarWrites.length;
  field('radarPortalUrl','https://autoplius.lt.invalid.example/skelbimai/test-12345678.html');field('radarPortalTitle','Testinis automobilis');field('radarPortalPrice','500,25');field('radarPortalLocation','Klaipėda');$('radarPortalForm').requestSubmit();
  check(w.__radarWrites.length===portalWrites&&$('radarPortalStatus').textContent.includes('originalią'),'Lookalike portal URL rejected');
  field('radarPortalUrl','https://autoplius.lt/skelbimai/test-12345678.html https://autoplius.lt/skelbimai/test-87654321.html');$('radarPortalForm').requestSubmit();
  check(w.__radarWrites.length===portalWrites&&$('radarPortalStatus').textContent.includes('vieną'),'Ambiguous shared text cannot silently choose listing');
  field('radarPortalUrl','Testinis bendrinimas: 9999 EUR PRIVATE-TEXT https://autoplius.lt/skelbimai/test-12345678.html?tracking=private');$('radarPortalForm').requestSubmit();
  await until(()=>cards().length===1&&ready()&&$('radarPortalStatus').textContent.includes('išsaugotas'),'portal capture');
  const portal=w.__radarWrites.at(-1);check(portal.key==='POST portal'&&portal.data.price===500.25&&portal.data.location==='Klaipėda'&&!portal.data.url.includes('tracking')&&!JSON.stringify(portal.data).includes('PRIVATE-TEXT'),'Actual entered price and original link preserved; share text stays local');
  check(cards()[0].textContent.includes('Šaltinis: Autoplius.lt')&&cards()[0].querySelector('a').href==='https://autoplius.lt/skelbimai/test-12345678.html'&&cards()[0].querySelector('a').rel==='noopener noreferrer','Portal link opens safely');
  const estimate=cards()[0].querySelector('details');estimate.open=true;
  const [sale,quick,review]=estimate.querySelectorAll('input');sale.value='800,25';quick.value='600,25';review.checked=true;
  estimate.querySelector('select').value='buyer_offer';estimate.querySelector('select').dispatchEvent(new w.Event('change'));estimate.querySelector('textarea').value='Sintetinis pasiūlymas <img src=x onerror=alert(1)>';
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Portal and estimate forms fit '+size)}
  estimate.querySelector('form').requestSubmit();
  await until(()=>ready()&&cards()[0]?.textContent.includes('Bruto kainų skirtumas:'),'private estimate saved');
  const assessment=w.__radarWrites.at(-1);check(assessment.key.endsWith('/assessment')&&assessment.data.target_resale===800.25&&assessment.data.resale===600.25&&assessment.data.review_confirmed===true&&!('expenses' in assessment.data),'Estimate sends separate prices without costs');
  check(w.__radarItems[0].assessment.gross_difference===300&&cards()[0].textContent.includes('Pirkimo biudžetas nepatvirtintas arba viršytas')&&cards()[0].textContent.includes('600.25')&&!cards()[0].querySelector('img'),'Estimated target and literal private evidence displayed safely');
  const opportunities=d.querySelector('[data-radar-status="opportunities"]');
  field('radarMaxPrice','1000');$('radarSettingsForm').requestSubmit();
  await until(()=>ready()&&$('radarOpportunityNote').textContent.includes('1')&&w.__radarState.settings.max_price===1000,'opportunity budget saved');
  opportunities.click();await until(()=>ready()&&cards().length===1,'qualified estimate visible');
  check(opportunities.getAttribute('aria-pressed')==='true'&&w.__radarCalls.some(x=>x.key==='GET items'&&x.url.includes('status=opportunities')),'Qualified offers use server-side filter');
  check(cards()[0].textContent.includes('100 € tikslas pagal savininko vertinimą'),'Reviewed gross spread qualifies only after budget is raised');
  field('radarMaxPrice','500');$('radarSettingsForm').requestSubmit();
  await until(()=>ready()&&cards().length===0,'below purchase budget hides estimate');
  field('radarMaxPrice','1000');$('radarSettingsForm').requestSubmit();
  await until(()=>ready()&&cards().length===1,'raising budget restores estimate');
  d.querySelector('[data-radar-status="all"]').click();await until(()=>ready()&&cards().length===1,'return to all');
  const beforeRegister=w.__radarWrites.length;
  const register=()=>cards()[0].querySelector('[data-radar-register]').click();
  $('sharedAutoRecognize').checked=true;register();
  await until(()=>$('sharedHint').value==='Testinis automobilis','radar registration lookup');
  check(!$('radarRegistrationNote').hidden,'Source registration is explicitly linked before upload');
  check(d.querySelector('[data-admin-page="valuation"]').getAttribute('aria-current')==='page'&&$('sharedHint').value==='Testinis automobilis','Radar opens manual car registration with source title');
  check(w.location.pathname==='/valdymas'&&new URL(w.location.href).searchParams.get('skiltis')==='vertinimas','Active registration route cannot masquerade as an open radar notification target');
  check(!$('sharedAutoRecognize').checked&&$('sharedPurchaseCost').value===''&&$('sharedQuick').value===''&&$('sharedValuation').hidden,'Source prices are not actual costs or approved prices; no draft automatically created');
  check(w.__radarWrites.length===beforeRegister,'Registration shortcut does not change radar, inventory or publication');
  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Registration fits '+size)}
  field('sharedHint','Kitas nebaigtas automobilis');d.querySelector('[data-admin-page="radar"]').click();await until(()=>ready()&&cards().length===1,'radar return');
  check(new URL(w.location.href).searchParams.get('skiltis')==='radaras','Returning to radar updates notification focus target without reload');
  register();check(!$('radarPanel').hidden&&$('sharedHint').value==='Kitas nebaigtas automobilis'&&$('radarFeedStatus').textContent.includes('jau yra duomenų'),'Registration preserves unsaved input');
  field('sharedHint','');
  d.querySelector('[data-admin-page="valuation"]').click();$('radarRegistrationCancel').click();
  check($('radarRegistrationNote').hidden,'Owner can detach the source before upload');
  check($('sharedAutoRecognize').checked,'Leaving manual radar registration restores normal automatic recognition');
  d.querySelector('[data-admin-page="radar"]').click();await until(()=>ready()&&cards().length===1,'radar return after detach');
  field('radarPortalTitle','Privatus nepateiktas tekstas');
  w.__radarHold='POST settings';field('radarInclude','Privatus testinis tekstas');$('radarSettingsForm').requestSubmit();await until(()=>w.__radarHolds.length===1,'old session save');const oldSave=w.__radarHolds.shift();
  $('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'logout while saving');oldSave.resolve();await wait(30);
  check(oldSave.signal.aborted&&$('radarInclude').value===''&&$('radarSettingsStatus').textContent===''&&$('radarPortalTitle').value==='','Late write never restores private settings or portal inputs after logout');
  $('sharedPassword').value='synthetic';$('sharedLogin').requestSubmit();await until(()=>!$('sharedAdmin').hidden,'login for expiry');d.querySelector('[data-admin-page="radar"]').click();await until(()=>ready(),'radar before401');
  w.__radarFail='GET items';w.__radarFailCode=401;$('radarRefresh').click();await until(()=>$('sharedAdmin').hidden,'expired session');
  check(!$('loginPanel').hidden&&cards().length===0&&$('radarInclude').value===''&&$('radarGroups').children.length===0,'401 revokes radar access and clears private caches');
  check(w.__radarExternal.length===0&&w.__radarPermissionCalls===0&&!w.__radarCalls.some(x=>x.key.includes('monitoring')),'No group network calls, permission prompts or monitoring activation');
  check(w.__errors.length===0&&w.__unexpected.length===0,'No unexpected browser or API errors: '+w.__errors.join(';')+' '+w.__unexpected.join(';'));
  frame.src='/valdymas?skiltis=radaras';await new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));w=frame.contentWindow;d=w.document;$=id=>d.getElementById(id);
  await until(()=>$('radarPanel')&&!$('radarPanel').hidden&&!$('radarSettingsFields').disabled,'direct radar entry');check(d.querySelector('[data-admin-page="radar"]').getAttribute('aria-current')==='page','Direct /valdymas?skiltis=radaras selects private radar');
  const originalDocument=d;
  field('sharedHint','Neišsaugotas automobilis');
  for(const [page,section] of Object.entries({valuation:'vertinimas',stock:'sandelis',buy:'supirkimas',transport:'transportavimas',ads:'reklama',radar:'radaras',clients:'klientai',finance:'finansai',settings:'nustatymai'})){
   d.querySelector('[data-admin-page="'+page+'"]').click();
   check(new URL(w.location.href).searchParams.get('skiltis')===section&&w.document===originalDocument,'Private panel route is accurate without reload: '+page);
  }
  check($('sharedHint').value==='Neišsaugotas automobilis','Route changes preserve unsaved registration');
  result.textContent='PASS '+checks+' radar browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>'''


GROUPS_PARENT = r'''<!doctype html><meta charset="utf-8"><title>AUTOVALTA isolated 500 saved groups</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1200px;border:0}</style>
<div id="result">RUNNING</div><iframe id="workspace" src="/valdymas?skiltis=radaras&fixture=groups500"></iframe>
<script>
const frame=document.getElementById('workspace'),result=document.getElementById('result');let started=false,checks=0;
function check(ok,label){if(!ok)throw Error(label);checks++}
function wait(ms){return new Promise(resolve=>setTimeout(resolve,ms))}
async function until(fn,label='500 groups'){for(let i=0;i<150;i++){if(fn())return;await wait(20)}throw Error('Timed out: '+label)}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  const w=frame.contentWindow,d=w.document,$=id=>d.getElementById(id);
  const field=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))};
  const cards=()=>$('radarGroups').querySelectorAll('article'),ready=()=>!$('radarSettingsFields').disabled&&!$('radarRefresh').disabled;
  await until(()=>$('radarPanel')&&!$('radarPanel').hidden&&ready()&&cards().length===25,'initial page');
  check(w.__radarState.groups.length===500&&$('radarGroupCount').textContent==='(500 / 500)','Server limit and all 500 metadata represented');
  check(cards().length===25&&$('radarGroupRange').textContent==='1–25 iš 500','Only first 25 group cards rendered');
  check($('radarGroupPrevious').disabled&&!$('radarGroupNext').disabled&&$('radarGroupRangeBottom').textContent==='1–25 iš 500','Pager range and boundaries at both ends');
  check(!$('radarGroupEditor').open&&$('radarSavedGroups').open,'Existing groups open compactly with editor collapsed');
  check($('radarGroupSave').disabled&&$('radarGroupCapacity').textContent.includes('500'),'New addition disabled with visible capacity explanation');
  check($('radarGroupLimitNote').textContent.includes('500')&&$('radarGroupSearchHelp').textContent.includes('išsaugotose'),'Saved-group search and current limit explained');
  const initialReads=w.__radarCalls.length;
  for(const size of [320,390]){
   frame.style.width=size+'px';await wait(30);
   check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'500-group first page fits '+size);
   for(const id of ['radarGroupSearch','radarGroupPrevious','radarGroupNext'])check($(id).getBoundingClientRect().height>=44,'Group tap target '+id+' '+size);
  }
  $('radarGroupNext').click();check(cards().length===25&&$('radarGroupRange').textContent==='26–50 iš 500'&&cards()[0].textContent.includes('026'),'Next page renders only next 25');
  $('radarGroupPreviousBottom').click();check($('radarGroupRange').textContent==='1–25 iš 500'&&$('radarGroupPreviousBottom').disabled,'Bottom previous pager works');
  field('radarGroupSearch','sveksnos ukininku iranga');
  check(cards().length===1&&cards()[0].textContent.includes('ŠVĖKŠNOS ŪKININKŲ ĮRANGA')&&$('radarGroupRange').textContent==='1–1 iš 1','Global name search finds 500th group without case or accents');
  check($('radarGroupPrevious').disabled&&$('radarGroupNext').disabled&&$('radarGroupPagerBottom').hidden,'Filtered single result has no extra pages');
  field('radarGroupSearch','SYNTHETIC-487/');check(cards().length===1&&cards()[0].textContent.includes('487'),'Global URL search finds group beyond displayed page');
  field('radarGroupSearch','neegzistuojanti testinė grupė');check(cards().length===0&&$('radarGroupRange').textContent==='0 iš 0'&&$('radarGroups').textContent.includes('Paiešką atitinkančių'),'No matches does not claim saved list is empty');
  $('radarGroupSearchClear').click();check(cards().length===25&&$('radarGroupSearch').value===''&&$('radarGroupRange').textContent==='1–25 iš 500','Clear returns to first unfiltered page');
  check(w.__radarCalls.length===initialReads,'Group search and paging make no network calls');
  $('radarGroupEditor').open=true;field('radarGroupName','501 testinė grupė');field('radarGroupUrl','https://www.facebook.com/groups/over-capacity/');
  const beforeFull=w.__radarWrites.length;$('radarGroupForm').requestSubmit();
  check(w.__radarWrites.length===beforeFull&&$('radarGroupStatus').textContent.includes('500'),'Submit handler also rejects a new 501st group');
  field('radarGroupSearch','sveksnos');const lastId=cards()[0].dataset.groupId;cards()[0].querySelector('button').click();
  check($('radarGroupEditor').open&&!$('radarGroupSave').disabled&&$('radarGroupName').value==='ŠVĖKŠNOS ŪKININKŲ ĮRANGA','Editing existing 500th group is allowed at full capacity');
  field('radarGroupName','Pakeista 500-oji grupė');field('radarInclude','Neišsaugota taisyklė');field('radarGroupSearch','synthetic-487/');
  check($('radarGroupName').value==='Pakeista 500-oji grupė','Search does not replace opened group edit');
  $('radarGroupSearchClear').click();$('radarGroupNext').click();
  check($('radarGroupName').value==='Pakeista 500-oji grupė'&&$('radarInclude').value==='Neišsaugota taisyklė','Paging preserves both unsaved forms');
  const expandedHeight=$('radarSavedGroups').getBoundingClientRect().height;$('radarSavedGroups').open=false;await wait(20);check($('radarGroupName').value==='Pakeista 500-oji grupė'&&$('radarInclude').value==='Neišsaugota taisyklė'&&$('radarSavedGroups').getBoundingClientRect().height<expandedHeight/2,'Collapsing long list preserves forms and frees layout space');
  $('radarSavedGroups').open=true;$('radarGroupForm').requestSubmit();await until(()=>ready()&&w.__radarState.groups.at(-1).name==='Pakeista 500-oji grupė','existing edit saved');
  check(w.__radarWrites.at(-1).key==='POST groups/'+lastId&&w.__radarState.groups.length===500,'Edit remains attached to correct off-page group without creating another');
  check($('radarInclude').value==='Neišsaugota taisyklė'&&$('radarGroupSave').disabled&&!$('radarGroupEditor').open,'Edit completion preserves rule draft and restores add capacity guard');
  for(let page=0;page<20&&!$('radarGroupNext').disabled;page++){$('radarGroupNext').click();check(cards().length<=25,'Every group page obeys DOM cap')}
  check($('radarGroupRange').textContent==='476–500 iš 500'&&$('radarGroupNext').disabled&&$('radarGroupNextBottom').disabled,'Last full page stops at 500');
  field('radarGroupSearch','Pakeista 500-oji');check($('radarGroupRange').textContent==='1–1 iš 1'&&cards()[0].dataset.groupId===lastId,'Search from last page resets offset');$('radarGroupSearchClear').click();
  // Simulate another owner window reducing the saved list. Explicit reload must adopt it.
  w.__seedRadarGroups(26);w.__radarState.revision++;$('radarRefresh').click();await until(()=>!$('radarConflict').hidden&&ready(),'cross-tab list change');
  check($('radarInclude').value==='Neišsaugota taisyklė'&&$('radarSettingsSave').disabled,'Group-list refresh does not silently replace dirty rules or baseline');
  $('radarReload').click();await until(()=>ready()&&$('radarGroupCount').textContent==='(26 / 500)','explicit 26-group reload');$('radarGroupNext').click();
  check(cards().length===1&&$('radarGroupRange').textContent==='26–26 iš 26','Last partial page contains one group');
  cards()[0].querySelectorAll('.radar-actions button')[1].click();cards()[0].querySelector('.radar-confirm button').click();await until(()=>ready()&&w.__radarState.groups.length===25,'last-page deletion');
  check(cards().length===25&&$('radarGroupRange').textContent==='1–25 iš 25'&&$('radarGroupPrevious').disabled&&$('radarGroupNext').disabled,'Deleting last card clamps page to populated previous page');
  check(!$('radarGroupSave').disabled&&$('radarGroupCapacity').hidden,'Deletion frees capacity for a new group');
  // Large private cache must be cleared on 401, including an already pending state body.
  w.__seedRadarGroups();w.__radarState.revision++;$('radarRefresh').click();await until(()=>!$('radarConflict').hidden&&ready(),'restore full fixture conflict');$('radarReload').click();await until(()=>ready()&&$('radarGroupCount').textContent==='(500 / 500)','full fixture restored');
  field('radarGroupSearch','synthetic');$('radarGroupNext').click();check($('radarGroupRange').textContent==='26–50 iš 500','Nonfirst private page before expiry');
  w.__radarHoldBody='GET state';$('radarRefresh').click();await until(()=>w.__radarHolds.length===1&&!$('radarRefresh').disabled,'pending private state');const pending=w.__radarHolds.shift();
  w.__radarFail='GET items';w.__radarFailCode=401;$('radarRefresh').click();await until(()=>$('sharedAdmin').hidden,'expired owner session');pending.resolve();await wait(40);
  check(pending.signal.aborted&&cards().length===0&&$('radarGroupSearch').value===''&&$('radarGroupRange').textContent===''&&$('radarGroupCount').textContent==='','401 and late 500-group response clear private search, range, counts and DOM');
  check($('radarGroupRangeBottom').textContent===''&&$('radarGroupSearch').disabled&&$('radarGroupNext').disabled&&$('radarGroupPrevious').disabled,'Private group pager cleared and disabled after401');
  $('radarGroupSearch').dispatchEvent(new w.Event('input',{bubbles:true}));$('radarGroupNext').click();check(cards().length===0,'Unauthenticated events cannot reveal cached groups');
  // New successful session starts on first page with no previous private search.
  $('sharedPassword').value='synthetic';$('sharedLogin').requestSubmit();await until(()=>!$('sharedAdmin').hidden&&ready()&&cards().length===25,'new owner session');
  check($('radarGroupSearch').value===''&&$('radarGroupRange').textContent==='1–25 iš 500'&&$('radarGroupPrevious').disabled,'New session has fresh first page and no stale filter');
  $('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'final logout');check(cards().length===0&&$('radarGroupSearch').value===''&&$('radarSavedGroupsSummary').textContent==='Išsaugotos grupės','Logout removes group totals and private controls again');
  check(w.__radarExternal.length===0&&w.__radarPermissionCalls===0&&!w.__radarCalls.some(x=>x.key.includes('monitoring')),'500-group management remains disconnected without external calls or activation');
  check(w.__errors.length===0&&w.__unexpected.length===0,'No unexpected browser errors: '+w.__errors.join(';')+' '+w.__unexpected.join(';'));
  result.textContent='PASS '+checks+' radar500 browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>'''


@contextmanager
def fixture_server(report=None):
    source = (ROOT / 'auto_parts.html').read_text(encoding='utf-8')
    page = source.replace('<script type="module">', OWNER_MOCK + RADAR_MOCK + '<script type="module">', 1).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            if self.path != '/test-result' or report is None or not 0 < length <= 8192:
                self.send_error(404)
                return
            report['result'] = self.rfile.read(length).decode('utf-8', 'replace')
            self.send_response(204)
            self.end_headers()
            report['event'].set()

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == '/test-radar':
                content, kind = PARENT.encode(), 'text/html; charset=utf-8'
            elif parsed.path == '/test-radar-500':
                content, kind = GROUPS_PARENT.encode(), 'text/html; charset=utf-8'
            elif parsed.path == '/valdymas':
                content, kind = page, 'text/html; charset=utf-8'
            elif parsed.path == '/autovalta-logo.webp':
                from auto_parts_image_delivery import logo_response
                kind, content = logo_response(parsed.query)
            elif parsed.path in ('/auto_parts_notifications.js', '/auto_parts_notifications_sw.js'):
                content, kind = (ROOT / parsed.path[1:]).read_bytes(), 'application/javascript; charset=utf-8'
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
        thread.join(timeout=3)


class RadarUiTests(unittest.TestCase):
    @unittest.skipUnless(NODE, 'Node unavailable')
    def test_javascript_syntax(self):
        source = (ROOT / 'auto_parts.html').read_text(encoding='utf-8')
        scripts = re.findall(r'<script type="module">(.*?)</script>', source, re.S)
        scripts += [re.search(r'<script>(.*?)</script>', text, re.S).group(1) for text in (RADAR_MOCK, PARENT, GROUPS_PARENT)]
        with tempfile.TemporaryDirectory() as temp:
            for index, script in enumerate(scripts):
                with self.subTest(script=index):
                    path = pathlib.Path(temp) / f'radar-{index}.mjs'
                    path.write_text(script)
                    run = subprocess.run([NODE, '--check', str(path)], capture_output=True, text=True, timeout=10)
                    self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(NODE, 'Node unavailable')
    def test_group_search_normalization_and_server_limit(self):
        source = (ROOT / 'auto_parts.html').read_text(encoding='utf-8')
        helpers = '\n'.join('const ' + name + '=' + re.search(r'const ' + name + r'=(.*?);', source).group(1) + ';' for name in ('text', 'groupSearchText', 'groupLimit'))
        script = "import assert from 'node:assert/strict'; let state={max_groups:500};\n" + helpers + r"""
assert.equal(groupLimit(),500);
state.max_groups=37;assert.equal(groupLimit(),37);
state={};assert.equal(groupLimit(),500);
assert.equal(groupSearchText('  ŠVĖKŠNOS ŪKININKŲ ĮRANGA '),'sveksnos ukininku iranga');
assert.equal(groupSearchText('ĄČĘĖĮŠŲŪŽ'),'aceeisuuz');
assert.equal(groupSearchText('S\u030cVE\u0307KS\u030cNA'),'sveksna');
const names=Array.from({length:500},(_,i)=>i===499?'ŠVĖKŠNOS ŪKININKŲ ĮRANGA':'Testinė grupė '+i);
assert.deepEqual(names.map((name,index)=>({name,index})).filter(row=>groupSearchText(row.name).includes(groupSearchText('SVEKSNOS UKININKU IRANGA'))).map(row=>row.index),[499]);
assert.equal(groupSearchText('https://www.facebook.com/groups/synthetic-487/').includes(groupSearchText('SYNTHETIC-487/')),true);
"""
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / 'radar-groups.mjs'
            path.write_text(script)
            run = subprocess.run([NODE, str(path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(NODE, 'Node unavailable')
    def test_radar_price_use_preserves_actual_cost_and_local_edit(self):
        content = (ROOT / 'auto_parts.html').read_text(encoding='utf-8')
        helper = content.split('function offerRadarDraftPrices(', 1)[1].split('function openDraft(', 1)[0]
        harness = r"""
import assert from 'node:assert/strict';
const ids={},el=id=>ids[id]??={value:'',hidden:true,disabled:false};
let admin=true,sessionGeneration=1,uploadGeneration=1,searchGeneration=1,submissionId='test',draftRevision=0,proposalDirty=false,quickAuto=true;
const editProposal=()=>{proposalDirty=true;searchGeneration++};
let resolve;
const api=path=>{assert.equal(path,'radar/items/test/draft-prices');return new Promise(r=>resolve=r)};
const job={id:'test',radar_id:'test',status:'needs_review',edit_revision:0};
el('sharedKind').value='car';el('sharedPurchaseCost').value='350';
offerRadarDraftPrices(job);
const button=el('sharedRadarPrices');assert.equal(button.hidden,false);
let task=button.onclick();
el('sharedMarket').value='720';editProposal();
resolve({suggestion:{radar_id:'test',target:700,quick:550}});
await task;assert.equal(el('sharedMarket').value,'720');
assert.equal(el('sharedQuick').value,'');assert.equal(el('sharedPurchaseCost').value,'350');
el('sharedMarket').value='';proposalDirty=false;
offerRadarDraftPrices(job);
task=button.onclick();resolve({suggestion:{radar_id:'test',target:700,quick:550}});await task;
assert.equal(el('sharedMarket').value,'700');assert.equal(el('sharedQuick').value,'550');
assert.equal(el('sharedPurchaseCost').value,'350');assert.equal(quickAuto,false);
"""
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / 'radar-price-suggestions.mjs'
            path.write_text('function offerRadarDraftPrices(' + helper + harness, encoding='utf-8')
            run = subprocess.run([NODE, str(path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)

    def run_browser(self, path, label, minimum):
        report = {'event': threading.Event()}
        with fixture_server(report) as base, browser_profile() as profile, tempfile.TemporaryFile() as logs:
            browser = subprocess.Popen([
                CHROME, '--headless=new', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
                '--no-first-run', '--disable-background-networking', f'--user-data-dir={profile}',
                '--window-size=1600,1300', base + path,
            ], stdout=logs, stderr=logs)
            try:
                finished = report['event'].wait(45)
            finally:
                browser.terminate()
                try:
                    browser.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    browser.kill()
                    browser.wait(timeout=5)
            logs.seek(0)
            self.assertTrue(finished, logs.read()[-4000:].decode('utf-8', 'replace'))
            self.assertRegex(report['result'], r'^PASS \d+ ' + label + r' browser assertions$', report['result'])
            self.assertGreaterEqual(int(report['result'].split()[1]), minimum)
            print(report['result'], flush=True)

    @unittest.skipUnless(CHROME, 'Chromium unavailable')
    def test_disconnected_owner_radar_in_browser(self):
        self.run_browser('/test-radar', 'radar', 60)

    @unittest.skipUnless(CHROME, 'Chromium unavailable')
    def test_500_saved_groups_in_browser(self):
        self.run_browser('/test-radar-500', 'radar500', 45)

    @unittest.skipUnless(CHROME and os.getenv('AUTOVALTA_SCREENSHOT_DIR'), 'Screenshots requested separately')
    def test_capture_disconnected_radar_mobile(self):
        self.capture_mobile('radar-mobile.png', 'prepared')

    @unittest.skipUnless(CHROME and os.getenv('AUTOVALTA_SCREENSHOT_DIR'), 'Screenshots requested separately')
    def test_capture_500_saved_groups_mobile(self):
        self.capture_mobile('radar-500-mobile.png', 'groups500')

    def capture_mobile(self, filename, fixture):
        target = pathlib.Path(os.environ['AUTOVALTA_SCREENSHOT_DIR']).resolve()
        target.mkdir(parents=True, exist_ok=True)
        output = target / filename
        with fixture_server() as base, browser_profile() as profile:
            run = subprocess.run([
                CHROME, '--headless=new', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
                '--no-first-run', '--disable-background-networking', f'--user-data-dir={profile}',
                '--hide-scrollbars', '--window-size=390,3300', '--virtual-time-budget=4000',
                '--screenshot=' + str(output), base + '/valdymas?skiltis=radaras&fixture=' + fixture,
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            self.assertTrue(output.exists() and output.stat().st_size > 1000)


if __name__ == '__main__':
    unittest.main()
