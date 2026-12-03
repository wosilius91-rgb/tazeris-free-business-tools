"""Browser checks for the separate AUTOVALTA showroom. No production writes."""
import base64
import functools
import http.server
import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

ROOT=pathlib.Path(__file__).resolve().parent
CHROME=shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
NODE=shutil.which("node")
PHOTO="/api/image/"+"a"*64
PHOTO2="/api/image/"+"b"*64
FIXTURE={"items":[
    {"id":"fixture-radio","name":"Dacia radijas","description":"Tik testinis radijo įrašas","quick":34.56,"status":"available","kind":"part","photos":[PHOTO,PHOTO2]},
    {"id":"fixture-sold","name":"Parduotas starteris","description":"Testinė parduota detalė","quick":27,"status":"sold","kind":"part","photos":[PHOTO]},
    {"id":"fixture-car","name":"Testinis automobilis","description":"Testinė transporto priemonė","quick":490,"status":"available","kind":"car","photos":[]}
]}

PARENT=r"""<!doctype html><meta charset="utf-8"><title>Isolated AUTOVALTA browser test</title>
<style>body{margin:0}iframe{display:block;width:390px;height:850px;border:0}</style>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine"></iframe>
<script>
const frame=document.getElementById('site'), result=document.getElementById('result');
let checks=0, started=false;
function check(ok,label){if(!ok)throw Error(label);checks++}
function wait(ms){return new Promise(r=>setTimeout(r,ms))}
async function until(fn){for(let i=0;i<80;i++){if(fn())return;await wait(30)}throw Error('Timed out waiting for fixture')}
async function run(){
 if(started)return;started=true;
 try{
  const w=frame.contentWindow,d=w.document,$=id=>d.getElementById(id);
  const nav=name=>d.querySelector('.navigation [data-view="'+name+'"]').click();
  const shown=name=>!d.querySelector('[data-page="'+name+'"]').hidden;
  await until(()=>$('cards')&&$('cards').querySelector('[data-item-id="fixture-radio"]'));
  check(d.title.includes('AUTOVALTA'),'Brand title');
  check(shown('home'),'Home shown');
  check(d.querySelectorAll('[data-page]:not([hidden])').length===1,'Only one page shown');
  check(d.querySelector('.brand img').getAttribute('src')==='/autovalta-logo.png','Original logo');
  check(!d.querySelector('#sharedAdmin'),'No admin app UI');
  check(d.querySelector('.brandplate img').getAttribute('src')==='/autovalta-logo.png'&&!d.querySelector('.hero-art svg'),'Original artwork, no artificial car drawing');
  for(const size of [320,360,390,768,1440]){
   frame.style.width=size+'px'; await wait(60);
   for(const name of ['home','buy','transport','parts','contact']){
    nav(name); await wait(15);
    check(shown(name),'Page '+name+' '+size);
    check(d.querySelectorAll('[data-page]:not([hidden])').length===1,'Only one page '+name);
    check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Horizontal overflow '+size+' '+name+' '+d.documentElement.scrollWidth+'/'+d.documentElement.clientWidth);
   }
  }
  frame.style.width='390px';nav('parts');
  check(w.location.pathname==='/svetaine/dalys','Actual catalogue route');
  check($('cards').querySelectorAll('article').length===6,'Stock and distinct sample cards');
  check($('cards').querySelectorAll('.tag.demo').length===3,'Samples labelled');
  $('search').value='Dacia';$('search').dispatchEvent(new w.Event('input'));
  check($('cards').querySelectorAll('article').length===1,'Search filter');
  let card=$('cards').querySelector('article');
  check(card.querySelector('img').getAttribute('src')==='/api/image/'+ 'a'.repeat(64),'Original inventory photo');
  check(card.querySelector('.price').textContent.includes('34,56'),'Quick price');
  const hit=card.querySelector('.photo-open');
  check(!!hit&&!$('lightbox').open,'Photo can be enlarged but is initially unchanged');
  hit.click();
  check($('lightbox').open&&!$('modal').open,'Photo opens independently of details');
  check($('lbImage').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Full-size original image path');
  check($('lbCount').textContent==='1 / 2','Photo counter');
  $('lbNext').click();
  check($('lbImage').getAttribute('src')==='/api/image/'+'b'.repeat(64)&&$('lbCount').textContent==='2 / 2','Full-screen next photo');
  $('lbPrev').click();
  check($('lbImage').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Full-screen previous photo');
  $('lbZoom').click();
  check($('lbStage').classList.contains('zoomed')&&$('lbZoom').getAttribute('aria-pressed')==='true','2x zoom');
  $('lbZoom').click();
  check(!$('lbStage').classList.contains('zoomed'),'Reset zoom');
  $('lightbox').dispatchEvent(new w.KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));
  check($('lbCount').textContent==='2 / 2','Keyboard navigation');
  $('lbClose').click();
  check(!$('lightbox').open&&!$('modal').open,'Close enlarged image only');
  card.querySelector('.cardbody button').click();
  check($('modal').open,'Detail modal opens');
  check($('modalTitle').textContent==='Dacia radijas','Correct item');
  const gallery=$('modalBody').querySelector('.gallery');
  gallery.querySelectorAll(':scope > button')[1].click();
  check(gallery.querySelector('img').getAttribute('src')==='/api/image/'+'b'.repeat(64),'Next gallery photo');
  gallery.querySelectorAll(':scope > button')[0].click();
  check(gallery.querySelector('img').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Previous gallery photo');
  gallery.querySelector('.photo-open').click();
  check($('lightbox').open&&$('modal').open,'Enlargement from product gallery');
  $('lbClose').click();
  check(!$('lightbox').open&&$('modal').open,'Return to unchanged product details');
  $('modalBody').querySelector('button.btn:not(.secondary)').click();
  check(shown('contact')&&!$('modal').open,'Item inquiry navigates to contact');
  check($('service').value==='parts'&&$('vehicle').value==='Dacia radijas','Item inquiry prefilled');
  check(!$('inquiry').checkValidity(),'Required location checked');
  $('place').value='Klaipėda';$('notes').value='Tik testas';$('inquiry').requestSubmit();
  check(!$('formresult').hidden&&$('formresult').textContent.includes('neišsiųsta'),'Safe form preview');
  check($('formresult').textContent.includes('Dacia radijas'),'Correct inquiry summary');
  $('notes').dispatchEvent(new w.Event('input',{bubbles:true}));
  check($('formresult').hidden,'Stale summary cleared');
  nav('transport');d.querySelector('[data-page="transport"] [data-service]').click();
  check(shown('contact')&&$('service').value==='transport','Transport inquiry route');
  check($('placeLabel').textContent==='Iš kur / į kur','Transport route label');
  nav('home');d.querySelector('.hero [data-service]').click();
  check(shown('contact')&&$('service').value==='buy','Purchase inquiry route');
  d.querySelector('.headerphone').click();
  check($('modal').open&&$('modalBody').textContent.includes('+370 600 00000'),'Demo number modal');
  check(!d.querySelector('a[href^="tel:"]'),'No accidental call');
  $('close').click();check(!$('modal').open,'Close modal');
  await until(()=>$('serviceTerritory').textContent.includes('Testinė teritorija'));
  check($('transportDetails').textContent.includes('Testinis tralo aprašymas'),'Private transport information connected');
  w.__config.phone='+37060000001';await w.loadPreviewConfig();
  check(d.querySelector('.headerphone').textContent==='+37060000001','Configured private phone updated');
  check(d.querySelector('[data-phone-text]').textContent==='+37060000001','Same phone in contacts');
  d.querySelector('.headerphone').click();
  check($('modalBody').textContent.includes('+37060000001')&&!d.querySelector('a[href^="tel:"]'),'Configured phone still not a live call');
  $('close').click();
  nav('parts');$('search').value='';$('search').dispatchEvent(new w.Event('input'));
  $('kind').value='car';$('kind').dispatchEvent(new w.Event('change'));
  check($('cards').querySelectorAll('article').length===2,'Car filter');
  $('kind').value='all';$('kind').dispatchEvent(new w.Event('change'));
  $('sort').value='low';$('sort').dispatchEvent(new w.Event('change'));
  check($('cards').firstElementChild.dataset.itemId==='fixture-sold','Ascending sort');
  $('cards').firstElementChild.querySelector('.cardbody button').click();
  check($('modalBody').textContent.includes('Prekė parduota'),'Sold status');
  check(!$('modalBody').querySelector('button.btn:not(.secondary)'),'No sold inquiry');
  $('close').click();
  $('sort').value='high';$('sort').dispatchEvent(new w.Event('change'));
  check($('cards').firstElementChild.dataset.itemId==='demo-2','Descending sort');
  $('search').value='NO SUCH PART';$('search').dispatchEvent(new w.Event('input'));
  check($('cards').querySelector('.empty'),'Empty state');
  $('cards').querySelector('.empty button').click();
  check($('search').value===''&&$('kind').value==='all'&&$('cards').querySelectorAll('article').length===6,'Reset filters');
  const requests=w.__requests;$('refresh').click();
  await until(()=>!$('refresh').disabled);
  check(w.__requests===requests+1,'Refresh catalogue');
  check(w.__unexpected===0,'No external requests or writes');
  check(w.__errors.length===0,'No JavaScript errors: '+w.__errors.join(';'));
  w.history.replaceState(null,'','/svetaine/supirkimas');w.dispatchEvent(new w.PopStateEvent('popstate'));
  check(shown('buy'),'History navigation');
  result.textContent='PASS '+checks+' browser assertions';
 }catch(e){result.textContent='FAIL '+checks+' '+e.message;console.error(e)}
}
frame.addEventListener('load',run);
if(frame.contentDocument&&frame.contentDocument.readyState==='complete'&&frame.contentDocument.getElementById('cards'))run();
</script>"""

class WebsiteTests(unittest.TestCase):
    @unittest.skipUnless(NODE,"Node unavailable")
    def test_javascript_syntax(self):
        for name in ("auto_parts_preview.html","auto_parts_preview_login.html"):
            with self.subTest(page=name), tempfile.TemporaryDirectory() as tmp:
                source=(ROOT/name).read_text(encoding="utf-8")
                scripts=re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>",source,re.S)
                self.assertTrue(scripts)
                for i,script in enumerate(scripts):
                    p=pathlib.Path(tmp)/f"script{i}.js"
                    p.write_text(script,encoding="utf-8")
                    run=subprocess.run([NODE,"--check",str(p)],capture_output=True,text=True,timeout=10)
                    self.assertEqual(run.returncode,0,run.stderr)

    @unittest.skipUnless(CHROME,"Chromium unavailable")
    def test_customer_website_in_browser(self):
        source=(ROOT/"auto_parts_preview.html").read_text(encoding="utf-8")
        mock="""<script>
window.__requests=0;window.__unexpected=0;window.__errors=[];window.__config={phone:'',territory:'Testinė teritorija',transport_details:'Testinis tralo aprašymas'};
window.addEventListener('error',e=>{if(e.message)window.__errors.push(e.message)});
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
window.fetch=async (url,options={})=>{
 if(url==='/api/preview/items'&&(!options.method||options.method==='GET')){
 window.__requests++;return new Response(JSON.stringify(FIXTURE),{status:200,headers:{'Content-Type':'application/json'}})}
 if(url==='/api/preview/config'&&(!options.method||options.method==='GET'))return new Response(JSON.stringify(window.__config),{status:200,headers:{'Content-Type':'application/json'}});
 window.__unexpected++;throw Error('Unexpected request '+url);
};
</script>""".replace("FIXTURE",json.dumps(FIXTURE,ensure_ascii=False))
        page=source.replace("<script>",mock+"<script>",1).encode()
        png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGOMSilmIAUwkaR6VMOohiGlAQDX0gFREIN0cwAAAABJRU5ErkJggg==")
        logo=(ROOT/"autovalta-logo.png").read_bytes()
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                if self.path=="/test":
                    data,kind=PARENT.encode(),"text/html; charset=utf-8"
                elif self.path.startswith("/svetaine"):
                    data,kind=page,"text/html; charset=utf-8"
                elif self.path=="/autovalta-logo.png":
                    data,kind=logo,"image/png"
                elif self.path in (PHOTO,PHOTO2):
                    data,kind=png,"image/png"
                else:
                    self.send_error(404);return
                self.send_response(200);self.send_header("Content-Type",kind);self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with tempfile.TemporaryDirectory() as profile:
                run=subprocess.run([CHROME,"--headless=new","--no-sandbox","--disable-dev-shm-usage","--disable-gpu","--no-first-run","--disable-background-networking",f"--user-data-dir={profile}","--window-size=1600,1000","--virtual-time-budget=12000","--dump-dom",f"http://127.0.0.1:{server.server_port}/test"],capture_output=True,text=True,timeout=40)
                self.assertEqual(run.returncode,0,run.stderr[-2000:])
                match=re.search(r'<div id="result">([^<]+)</div>',run.stdout)
                self.assertIsNotNone(match,run.stdout[:1000])
                result=match.group(1)
                self.assertRegex(result,r"^PASS \d+ browser assertions$",result)
                self.assertGreaterEqual(int(result.split()[1]),90)
                print(result,flush=True)
        finally:
            server.shutdown();server.server_close()
