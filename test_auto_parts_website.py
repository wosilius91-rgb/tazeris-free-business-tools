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
from contextlib import contextmanager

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
    {"id": CAR, "name": "Testinis automobilis", "description": "Testinė transporto priemonė", "quick": 490, "status": "available", "kind": "car", "photos": []},
]}

MOCK = r"""<script>
window.__requests=0;window.__unexpected=0;window.__errors=[];window.__writes=[];
window.__failNext=false;window.__delayNext=false;window.__resolveInquiry=null;
window.__empty=false;window.__itemsFailure=false;
const fixtureVariant=new URLSearchParams(location.search).get('fixture')||'private';
window.__config={name:'AUTOVALTA',phone:fixtureVariant==='configured'?'+37060000001':'',email:'',territory:'Testinė teritorija',transport_details:'Testinis tralo aprašymas',services:{buy:true,transport:false,parts:true},mode:fixtureVariant==='public'?'public':'private',accepting_inquiries:true,privacy_contact:'Testinis kontaktas',inquiry_photos:{max_count:3,max_bytes:1048576,max_dimension:1600}};
window.addEventListener('error',e=>{if(e.message)window.__errors.push(e.message)});
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
window.fetch=async (url,options={})=>{
 const method=options.method||'GET';
 const response=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json'}});
 if(url==='/api/website/items'&&method==='GET'){
  window.__requests++;
  if(window.__itemsFailure)return response({error:'Testinis laikinas sutrikimas'},503);
  return response(window.__empty?{items:[]}:FIXTURE);
 }
 if(url==='/api/website/config'&&method==='GET')return response(window.__config);
 if(url==='/api/website/inquiries'&&method==='POST'){
  const data=JSON.parse(options.body);window.__writes.push(data);
  if(window.__failNext){window.__failNext=false;return response({error:'Testinis išsaugojimo sutrikimas. Bandykite dar kartą.'},503)}
  if(window.__delayNext){window.__delayNext=false;await new Promise(resolve=>window.__resolveInquiry=resolve)}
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
  check(d.querySelector('.brand img').getAttribute('src')==='/autovalta-logo.png','Original logo');
  check(!d.querySelector('#sharedAdmin'),'Separate customer and administrator UI');
  check(!d.body.textContent.includes('+370 600 00000'),'No invented phone number');
  check(!d.querySelector('a[href^="tel:"]'),'No call link without configured phone');
  check(!d.querySelector('.tag.demo'),'No invented catalogue entries');
  check(!$('heroTerritory').hidden&&$('heroTerritory').textContent.includes('Testinė teritorija'),'Configured territory visible in first-screen offer');
  check(!$('businessIdentityBlock').hidden&&$('businessIdentity').textContent==='Testinis kontaktas','Configured business identity visible in contacts');
  check($('footerBusinessIdentity').textContent==='Testinis kontaktas','Same configured identity in footer');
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
  input('search','Dacia');
  check($('cards').querySelectorAll('article').length===1,'Search filter');
  const card=$('cards').querySelector('article');
  check(card.querySelector('img').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Original inventory photo');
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
  check(gallery.querySelector('img').getAttribute('src')==='/api/image/'+'b'.repeat(64),'Product gallery next photo');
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
  check(shown('privacy'),'Privacy information opens from consent');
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
  check($('cards').querySelectorAll('article').length===1,'Car filter');
  $('kind').value='all';$('kind').dispatchEvent(new w.Event('change'));
  $('sort').value='low';$('sort').dispatchEvent(new w.Event('change'));
  check($('cards').firstElementChild.dataset.itemId==='22222222-2222-4222-8222-222222222222','Ascending price');
  $('cards').firstElementChild.querySelector('.cardbody button').click();
  check($('modalBody').textContent.includes('parduota'),'Sold status');
  check(!$('modalBody').querySelector('button.btn:not(.secondary)'),'No sold-item inquiry');
  $('close').click();
  $('sort').value='high';$('sort').dispatchEvent(new w.Event('change'));
  check($('cards').firstElementChild.dataset.itemId==='33333333-3333-4333-8333-333333333333','Descending price');
  input('search','NO SUCH PART');
  check($('cards').querySelector('.empty'),'No-results state');
  $('cards').querySelector('.empty button').click();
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
  d.querySelector('[data-view="transport"]').click();
  check(d.querySelector('[data-page="transport"]').textContent.toLocaleLowerCase('lt').includes('ruošiama')||d.querySelector('[data-page="transport"]').textContent.toLocaleLowerCase('lt').includes('planuojama'),'Inactive transport described accurately');
  const transportButton=d.querySelector('[data-page="transport"] [data-service]');
  check(!transportButton||transportButton.hidden||transportButton.disabled||transportButton.getAttribute('aria-disabled')==='true','Inactive public transport cannot be ordered');
  const option=d.querySelector('#service option[value="transport"]');
  check(!option||option.disabled||option.hidden,'Inactive public transport excluded from form');
  check(!Array.from(d.querySelectorAll('a[href="/valdymas"]')).some(x=>x.offsetParent!==null),'Private admin link absent publicly');
  check(w.__writes.length===0&&w.__unexpected===0,'Public fixture performed no unexpected writes');
  check(w.__errors.length===0,'No public-mode errors');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(e){result.textContent='FAIL '+checks+' '+e.message;console.error(e)}
});
</script>"""


@contextmanager
def fixture_server():
    source = (ROOT / "auto_parts_preview.html").read_text(encoding="utf-8")
    page = source.replace("<script>", MOCK + "<script>", 1).encode()
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGOMSilmIAUwkaR6VMOohiGlAQDX0gFREIN0cwAAAABJRU5ErkJggg==")
    logo = (ROOT / "autovalta-logo.png").read_bytes()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/test":
                data, kind = PARENT.encode(), "text/html; charset=utf-8"
            elif self.path == "/test-configured":
                data, kind = CONFIGURED_PARENT.encode(), "text/html; charset=utf-8"
            elif self.path.startswith("/svetaine"):
                data, kind = page, "text/html; charset=utf-8"
            elif self.path == "/autovalta-logo.png":
                data, kind = logo, "image/png"
            elif self.path in (PHOTO, PHOTO2):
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
        for name, source in (("mock", MOCK), ("test", PARENT), ("contacts", CONFIGURED_PARENT)):
            with self.subTest(page=name), tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "fixture.js"
                path.write_text(re.search(r"<script>(.*?)</script>", source, re.S).group(1), encoding="utf-8")
                run = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, 0, run.stderr)

    def run_browser(self, url, minimum_checks):
        with tempfile.TemporaryDirectory() as profile:
            run = subprocess.run([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--window-size=1600,1000", "--virtual-time-budget=18000", "--dump-dom", url,
            ], capture_output=True, text=True, timeout=45)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])
            match = re.search(r'<div id="result">([^<]+)</div>', run.stdout)
            self.assertIsNotNone(match, run.stdout[:1000])
            result = match.group(1)
            self.assertRegex(result, r"^PASS \d+ browser assertions$", result)
            self.assertGreaterEqual(int(result.split()[1]), minimum_checks)
            print(result, flush=True)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_customer_website_in_browser(self):
        with fixture_server() as base:
            self.run_browser(base + "/test", 120)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_contact_and_service_modes(self):
        with fixture_server() as base:
            self.run_browser(base + "/test-configured", 10)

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
            ):
                with self.subTest(view=name), tempfile.TemporaryDirectory() as profile:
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
