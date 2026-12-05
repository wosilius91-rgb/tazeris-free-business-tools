"""Owner-confirmed inquiry erasure, privacy and asynchronous UI regressions."""
import base64
import http.server
import json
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


A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
D = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
CLIENTS = [
    {"id": A, "reference": "AV-ERASE-1001", "service": "parts", "mode": "public", "source": "public_customer", "status": "done", "revision": 3, "erased_at": None,
     "name": "Testinis užbaigtas klientas", "phone": "+37060000002", "email": "uzbaigtas@example.test", "vehicle": "Testinė užbaigta prekė", "place": "Testinė vieta", "notes": "Tik sintetinė privati žinutė", "photos": ["/api/image/" + "a" * 64, "/api/image/" + "b" * 64], "created_at": "2026-12-04T12:00:00+00:00"},
    {"id": B, "reference": "AV-ERASE-1002", "service": "buy", "mode": "public", "source": "public_customer", "status": "new", "revision": 1, "erased_at": None,
     "name": "Testinis aktyvus klientas", "phone": "+37060000003", "email": "", "vehicle": "Testinis aktyvus automobilis", "place": "Testinė vieta", "notes": "Aktyvi užklausa", "photos": [], "created_at": "2026-12-04T13:00:00+00:00"},
    {"id": C, "reference": "AV-ERASE-1003", "service": "transport", "mode": "private", "source": "private_internal", "status": "done", "revision": 7, "erased_at": None,
     "name": "Kitas testinis klientas", "phone": "+37060000004", "email": "", "vehicle": "Kitas testinis automobilis", "place": "Testinė vieta", "notes": "Kitos užklausos turinys", "photos": ["/api/image/" + "b" * 64], "created_at": "2026-12-04T14:00:00+00:00"},
    {"id": D, "reference": "AV-ERASE-1004", "mode": "public", "source": "public_customer", "status": "done", "revision": 5,
     "created_at": "2026-12-04T15:00:00+00:00", "updated_at": "2026-12-05T10:00:00+00:00", "erased_at": "2026-12-05T10:00:00+00:00", "photos": [],
     # Even an old cached payload must not display personal fields once marked erased.
     "name": "NEGALIMA RODYTI IŠTRINTO KLIENTO", "phone": "+37060000005", "notes": "NEGALIMA RODYTI IŠTRINTO TEKSTO"},
]

ERASURE_MOCK = r'''<script>
window.__clients=ERASURE_CLIENTS;window.__eraseWrites=[];window.__heldErasures=[];window.__heldReads=[];
window.__holdErase=false;window.__holdRead=false;window.__eraseFailure=0;window.__honorAbort=false;window.__commitBeforeFailure=false;
const ownerFetch=window.fetch;
const eraseFixture=id=>{
 const index=window.__clients.findIndex(item=>item.id===id),item=window.__clients[index];
 const erased={id:item.id,reference:item.reference,mode:item.mode,source:item.source,status:'done',revision:item.revision+1,created_at:item.created_at,updated_at:'2026-12-05T12:00:00+00:00',erased_at:'2026-12-05T12:00:00+00:00',photos:[]};
 window.__clients[index]=erased;return erased;
};window.__eraseFixture=eraseFixture;
window.fetch=async (url,options={})=>{
 const path=new URL(url,location.origin),method=options.method||'GET',body=options.body?JSON.parse(options.body):null;
 const reply=(value,status=200)=>new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
 if(path.pathname==='/api/login'&&method==='POST'){window.__session=true;return reply({ok:true})}
 if(path.pathname==='/api/inquiries'&&method==='GET'){
  window.__queries.push(url);
  let rows=window.__clients.filter(item=>(!path.searchParams.get('status')||item.status===path.searchParams.get('status'))&&(!path.searchParams.get('service')||item.service===path.searchParams.get('service')));
  const query=(path.searchParams.get('q')||'').toLocaleLowerCase('lt');if(query)rows=rows.filter(item=>[item.name,item.phone,item.vehicle,item.reference].some(value=>String(value||'').toLocaleLowerCase('lt').includes(query)));
  const snapshot={inquiries:JSON.parse(JSON.stringify(rows)),has_more:false,next_offset:null};
  if(window.__holdRead){window.__holdRead=false;await new Promise(resolve=>window.__heldReads.push({resolve}))}
  return reply(snapshot);
 }
 if(/^\/api\/inquiries\/[a-f0-9-]{36}\/erase$/.test(path.pathname)&&method==='POST'){
  const id=path.pathname.split('/')[3],failure=window.__eraseFailure,commit=window.__commitBeforeFailure;window.__eraseFailure=0;window.__commitBeforeFailure=false;
  window.__eraseWrites.push({id,...body,signal:options.signal});if(failure===401)window.__session=false;
  if(window.__holdErase){window.__holdErase=false;await new Promise((resolve,reject)=>{window.__heldErasures.push({resolve,signal:options.signal});if(window.__honorAbort)options.signal?.addEventListener('abort',()=>reject(new DOMException('Synthetic request timeout','AbortError')),{once:true})})}
  if(failure){if(commit)eraseFixture(id);return reply({error:failure===401?'Prisijunkite.':failure===409?'Užklausa pakeista kitame lange. Atnaujinkite sąrašą.':'Testinis atsakymo sutrikimas.'},failure)}
  const item=window.__clients.find(row=>row.id===id);
  if(item?.erased_at)return reply({error:'Šios užklausos asmens duomenys jau ištrinti. Atnaujinkite sąrašą.'},410);
  if(!item||item.status!=='done'||item.revision!==body.revision)return reply({error:'Užklausa pakeista kitame lange. Atnaujinkite sąrašą.'},409);
  if(body.confirm!==true)return reply({error:'Patvirtinkite ištrynimą.'},400);
  return reply({ok:true,inquiry:eraseFixture(id),erasure:{deleted_photos:1,retained_shared_photos:1}});
 }
 return ownerFetch(url,options);
};
</script>'''.replace("ERASURE_CLIENTS", json.dumps(CLIENTS, ensure_ascii=False))

PARENT = r'''<!doctype html><meta charset="utf-8"><title>Isolated inquiry erasure</title>
<style>body{margin:0}iframe{display:block;width:390px;height:1100px;border:0}</style>
<div id="result">RUNNING</div><iframe id="workspace" src="/valdymas"></iframe>
<script>
const frame=document.getElementById('workspace'),result=document.getElementById('result');let started=false,checks=0,w,d;
const A='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',B='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',C='cccccccc-cccc-4ccc-8ccc-cccccccccccc',D='dddddddd-dddd-4ddd-8ddd-dddddddddddd';
const $=id=>d.getElementById(id),wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const card=id=>$('customerList').querySelector('[data-id="'+id+'"]'),action=(id,name)=>card(id)?.querySelector('[data-action="erase-'+name+'"]');
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn,label){for(let i=0;i<120;i++){if(fn())return;await wait(30)}throw Error('Timeout: '+label+'; status='+$('customerStatus')?.textContent+'; errors='+w.__errors?.join(';'))}
function nav(name){d.querySelector('[data-admin-page="'+name+'"]').click()}
async function clients(){nav('clients');await until(()=>card(A)&&card(D)&&!$('customerRefresh').disabled,'client list')}
async function fresh(){const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));frame.src='/valdymas?case='+Date.now();await ready;w=frame.contentWindow;d=w.document;await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden,'signed-in owner');await clients()}
function open(id=A){action(id,'open').click()}
function submit(id=A){action(id,'confirm').click()}
function healthy(label){check(w.__unexpected.length===0&&w.__errors.length===0,label+': '+w.__unexpected.join(';')+' '+w.__errors.join(';'))}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  w=frame.contentWindow;d=w.document;await until(()=>$('sharedAdmin')&&!$('sharedAdmin').hidden,'initial owner');await clients();
  check(!action(B,'open')&&!!action(A,'open')&&!!action(C,'open'),'Only completed personal records offer erasure');
  check(card(D).classList.contains('customer-erased')&&card(D).textContent.includes('Asmens duomenys ištrinti'),'Stored tombstone is clearly labelled');
  check(!card(D).querySelector('a,button,img')&&!card(D).textContent.includes('NEGALIMA RODYTI'),'Tombstone never renders old personal fields or reopen controls');
  open();check(w.__eraseWrites.length===0&&!card(A).querySelector('.customer-erase-confirmation').hidden,'Opening explicit confirmation never sends deletion');
  check(card(A).querySelector('h5').textContent.includes('AV-ERASE-1001')&&card(A).querySelector('.customer-erase-confirmation').textContent.includes('teisiniam reikalavimui'),'Confirmation identifies exact record and retention responsibility');
  check(card(A).querySelector('.customer-erase-confirmation').textContent.includes('atsarginės kopijos')&&d.activeElement===action(A,'cancel'),'Backup limitation is explicit and initial focus is on cancel');
  action(A,'cancel').click();check(card(A).querySelector('.customer-erase-confirmation').hidden&&w.__eraseWrites.length===0&&d.activeElement===action(A,'open'),'Cancel preserves record and restores focus');
  open();action(A,'cancel').dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));check(card(A).querySelector('.customer-erase-confirmation').hidden&&w.__eraseWrites.length===0,'Escape cancels without mutation');
  open();for(const width of [320,390]){frame.style.width=width+'px';await wait(35);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2&&card(A).scrollWidth<=card(A).clientWidth+2,'Erasure confirmation fits '+width+' px')}

  w.__holdRead=true;$('customerRefresh').click();await until(()=>w.__heldReads.length===1,'old read before deletion');
  w.__holdErase=true;submit();await until(()=>w.__heldErasures.length===1,'pending erasure');
  check(w.__eraseWrites.length===1&&w.__eraseWrites[0].id===A&&w.__eraseWrites[0].revision===3&&w.__eraseWrites[0].confirm===true,'Only explicit confirmation sends exact id and revision');
  submit();check(w.__eraseWrites.length===1&&Array.from(card(A).querySelectorAll('button')).every(button=>button.disabled),'Pending erasure locks duplicate taps and status changes');
  w.__heldReads[0].resolve();await until(()=>!$('customerRefresh').disabled,'read while erasure pending');
  check(Array.from(card(A).querySelectorAll('button')).every(button=>button.disabled)&&card(A).textContent.includes('Trinami'),'A refreshed card cannot start a second pending erasure');
  w.__holdRead=true;$('customerRefresh').click();await until(()=>w.__heldReads.length===2,'second old read');
  w.__heldErasures[0].resolve();await until(()=>card(A).classList.contains('customer-erased'),'confirmed erasure');
  check(!card(A).querySelector('a,img,button')&&!card(A).textContent.includes('Testinis užbaigtas klientas')&&!card(A).textContent.includes('Tik sintetinė privati žinutė'),'Success removes contact links, photos, text and mutable controls');
  check(card(A).textContent.includes('AV-ERASE-1001')&&card(A).textContent.includes('Ištrinta:'),'Minimal reference and erasure time remain visible');
  check($('customerStatus').textContent.includes('Kitur naudojamų nuotraukų palikta: 1'),'Shared attachment outcome never claims every copy was deleted');
  check(card(C).textContent.includes('Kitas testinis klientas')&&!!card(C).querySelector('img'),'Other inquiry and its shared photo remain visible');
  w.__heldReads[1].resolve();await until(()=>!$('customerRefresh').disabled,'late old list after erasure');
  check(card(A).classList.contains('customer-erased')&&!$('customerList').textContent.includes('Testinis užbaigtas klientas'),'Late successful list snapshot cannot resurrect erased personal data');healthy('Successful erasure');

  await fresh();open();w.__clients.find(item=>item.id===A).revision=4;submit();await until(()=>!action(A,'reload').hidden,'stale revision');
  check(!card(A).classList.contains('customer-erased')&&card(A).textContent.includes('kitame lange'),'409 explains conflict and never invents success');
  check(action(A,'confirm').hidden&&action(A,'cancel').hidden&&!action(A,'reload').disabled&&w.__eraseWrites.length===1,'Conflict requires a fresh read before another explicit confirmation');
  action(A,'reload').click();await until(()=>!$('customerRefresh').disabled&&!action(A,'open').disabled,'conflict refresh');
  open();submit();await until(()=>card(A).classList.contains('customer-erased'),'confirmed latest version');check(w.__eraseWrites.length===2&&w.__eraseWrites[1].revision===4,'Reconfirmation uses refreshed revision');healthy('409 recovery');

  await fresh();open();w.__eraseFixture(A);submit();await until(()=>!action(A,'reload').hidden,'already erased');
  check(card(A).textContent.includes('jau ištrinti')&&action(A,'confirm').hidden,'410 explains prior erasure without retrying mutation');
  action(A,'reload').click();await until(()=>card(A).classList.contains('customer-erased'),'410 refresh');check(!card(A).querySelector('a,button,img'),'Refreshing an already erased record removes stale contacts');healthy('410 recovery');

  await fresh();open();w.__eraseFailure=503;w.__commitBeforeFailure=true;submit();await until(()=>!action(A,'reload').hidden,'unconfirmed outcome');
  check(card(A).textContent.includes('rezultatas nepatvirtintas')&&!card(A).classList.contains('customer-erased'),'Lost response does not invent success or claim the server did nothing');
  action(A,'reload').click();await until(()=>card(A).classList.contains('customer-erased'),'confirm committed outcome by read');check(w.__eraseWrites.length===1,'Uncertain result is resolved by reading, without another erase');healthy('Uncertain response recovery');

  await fresh();const timer=w.setTimeout;w.setTimeout=(fn,ms,...args)=>timer(fn,ms===20000?40:ms,...args);w.__honorAbort=true;w.__holdErase=true;open();submit();
  await until(()=>!action(A,'reload').hidden,'erasure timeout');check(w.__heldErasures[0].signal.aborted&&card(A).textContent.includes('Atsakymo sulaukti nepavyko'),'Timeout aborts transport and shows an honest unconfirmed result');w.setTimeout=timer;
  check(!action(A,'reload').disabled&&action(A,'confirm').hidden,'Timeout unlocks read recovery, not an unsafe blind retry');healthy('Timeout');

  await fresh();open();w.__eraseFailure=401;submit();await until(()=>$('sharedAdmin').hidden&&$('customerList').children.length===0,'401 expiry');
  check(!$('loginPanel').hidden&&!$('shared').textContent.includes('Testinis užbaigtas klientas')&&!$('customerList').querySelector('a,img'),'401 clears owner records and returns to login');healthy('401 privacy');

  await fresh();open();w.__holdErase=true;submit();await until(()=>w.__heldErasures.length===1,'pending logout erasure');const late=w.__heldErasures[0];nav('settings');$('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'logout');const reads=w.__queries.length;
  check(late.signal.aborted&&$('customerList').children.length===0,'Logout aborts pending request and clears all customer UI');late.resolve();await wait(80);
  check($('sharedAdmin').hidden&&$('customerList').children.length===0&&$('customerStatus').textContent===''&&w.__queries.length===reads,'Late successful erase cannot restore UI or request customer data after logout');healthy('Late success after logout');

  await fresh();open();w.__eraseFailure=401;w.__holdErase=true;submit();await until(()=>w.__heldErasures.length===1,'old session response');const old=w.__heldErasures[0];nav('settings');$('sharedLogout').click();await until(()=>$('sharedAdmin').hidden,'old session logout');
  $('sharedPassword').value='synthetic-fixture-login';$('sharedLogin').requestSubmit();await until(()=>!$('sharedAdmin').hidden,'new login');await clients();old.resolve();await wait(80);
  check(!$('sharedAdmin').hidden&&card(A)&&!card(A).classList.contains('customer-erased'),'Late 401 from old session cannot log out or alter a new session');healthy('Old session generation');
  result.textContent='PASS '+checks+' erasure browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>'''


@contextmanager
def fixture_server(report):
    source = (ROOT / "auto_parts.html").read_text(encoding="utf-8")
    page = source.replace('<script type="module">', OWNER_MOCK + ERASURE_MOCK + '<script type="module">', 1).encode()
    photo = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII=")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if self.path != "/test-result" or not 0 < length <= 8192:
                self.send_error(404)
                return
            report["result"] = self.rfile.read(length).decode("utf-8", "replace")
            self.send_response(204)
            self.end_headers()
            report["event"].set()

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/test-erasure":
                content, kind = PARENT.encode(), "text/html; charset=utf-8"
            elif parsed.path == "/valdymas":
                content, kind = page, "text/html; charset=utf-8"
            elif re.fullmatch(r"/api/image/[ab]{64}", parsed.path):
                content, kind = photo, "image/png"
            elif parsed.path == "/autovalta-logo.webp":
                from auto_parts_image_delivery import logo_response
                kind, content = logo_response(parsed.query)
            elif parsed.path in ("/auto_parts_notifications.js", "/auto_parts_notifications_sw.js"):
                content, kind = (ROOT / parsed.path[1:]).read_bytes(), "application/javascript; charset=utf-8"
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


class InquiryErasureUiTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "Node unavailable")
    def test_javascript_syntax(self):
        for source in (ERASURE_MOCK, PARENT):
            script = re.search(r"<script>(.*?)</script>", source, re.S).group(1)
            with tempfile.TemporaryDirectory() as temp:
                path = pathlib.Path(temp) / "erasure.js"
                path.write_text(script)
                run = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_owner_confirmed_erasure_in_browser(self):
        report = {"event": threading.Event()}
        with fixture_server(report) as base, browser_profile() as profile, tempfile.TemporaryFile() as logs:
            browser = subprocess.Popen([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--window-size=1600,1200", base + "/test-erasure",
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
            self.assertRegex(report["result"], r"^PASS \d+ erasure browser assertions$", report["result"])
            self.assertGreaterEqual(int(report["result"].split()[1]), 35)
            print(report["result"], flush=True)


if __name__ == "__main__":
    unittest.main()
