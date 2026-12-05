"""Real customer HTTP + PostgreSQL + Chrome contract on 500 synthetic products."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import uuid

from PIL import Image

import auto_parts_image_delivery as images
import auto_parts_settings as settings
import auto_parts_storage as store
import auto_parts_website as website
from auto_parts_server import Handler, ThreadingHTTPServer
from test_auto_parts_recognition_ui import browser_profile

CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
NODE = shutil.which("node")
ROOT = Path(__file__).resolve().parent
LAST_ID = str(uuid.UUID(int=500))

PARENT = r"""<div id="fixtureResult">RUNNING</div><script>
let checks=0,started=false;
function check(ok,label){if(!ok)throw Error(label);checks++}
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(fn,label){for(let i=0;i<200;i++){if(fn())return;await wait(30)}throw Error('Timed out: '+label)}
const lastId='LAST_ID';
window.addEventListener('load',async()=>{
 if(started)return;started=true;
 let result;
 try{
  const w=window,d=document,$=id=>d.getElementById(id);
  d.querySelector('[data-view="parts"]').click();
  const cards=()=>Array.from($('cards').querySelectorAll('article'));
  const input=(id,value)=>{$(id).value=value;$(id).dispatchEvent(new w.Event('input',{bubbles:true}))};
  await until(()=>cards().length===24&&!$('refresh').disabled&&!$('inquiryFields').disabled,'first real page');
  check($('status').textContent.includes('24 iš 500'),'Server count includes full catalog');
  check(!cards().some(node=>node.dataset.itemId===lastId),'500th product is beyond first page');
  check(!$('loadMore').hidden,'Load more visible');
  const first=cards()[0],firstPhoto=first.querySelector('img');
  await until(()=>firstPhoto.complete&&firstPhoto.naturalWidth>0,'real thumbnail decode');
  check(firstPhoto.currentSrc.includes('?w='),'Card loads an actual derivative');
  check(firstPhoto.naturalWidth<=960,'Card image has bounded dimensions');
  check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Mobile initial layout fits');
  $('loadMore').click();
  await until(()=>cards().length===48&&!$('refresh').disabled,'second real page');
  check(cards()[0]===first,'Loading more preserves first card DOM');
  check(new Set(cards().map(node=>node.dataset.itemId)).size===48,'No duplicate real rows');
  input('search','Bandymo detalė 0500');
  await until(()=>cards().length===1&&cards()[0].dataset.itemId===lastId&&!$('refresh').disabled,'global search');
  check($('status').textContent.includes('1 iš 1'),'Search has accurate global count');
  check($('loadMore').hidden,'Single search result has no more pages');
  input('search','');
  await until(()=>cards().length===24&&!$('refresh').disabled,'reset search');
  $('sort').value='low';$('sort').dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(()=>cards().length===24&&cards()[0].dataset.itemId===lastId&&!$('refresh').disabled,'global price sort');
  check(cards()[0].querySelector('.price').textContent.includes('1,00'),'Lowest price comes from beyond first page');
  $('sort').value='default';$('sort').dispatchEvent(new w.Event('change',{bubbles:true}));
  await until(()=>cards().length===24&&!cards().some(node=>node.dataset.itemId===lastId)&&!$('refresh').disabled,'reset sort');
  w.history.pushState(null,'','/svetaine/dalys?preke='+lastId);
  w.dispatchEvent(new w.PopStateEvent('popstate'));
  await until(()=>$('modal').open&&$('modalTitle').textContent==='Bandymo detalė 0500','direct product endpoint');
  check(cards().length===24,'Deep link does not load all 500 products');
  check($('modalBody').querySelector('.detailprice').textContent.includes('1,00'),'Detail contains actual public price');
  $('modalBody').querySelector('.photo-open').click();
  await until(()=>$('lbImage').complete&&$('lbImage').naturalWidth===1600,'full original image');
  check(!$('lbImage').getAttribute('src').includes('?'),'Zoom retains original URL');
  check($('lightbox').open&&$('modal').open,'Original opens above product details');
  $('lbClose').click();
  $('itemInquiry').click();
  check($('vehicle').value==='Bandymo detalė 0500','Selected product passes to inquiry');
  input('customerName','Testinis klientas');input('customerPhone','+37061234568');
  input('place','Izoliuoto bandymo vieta');input('notes','Tik sintetinis 500 prekių bandymas.');
  $('consent').checked=true;$('consent').dispatchEvent(new w.Event('change',{bubbles:true}));
  check($('inquiry').checkValidity(),'Real customer form validates');
  $('submitInquiry').click();
  await until(()=>$('formresult').textContent.includes('Jūsų užklausa gauta.'),'real persisted inquiry');
  check($('formresult').textContent.includes('AV-'),'Saved inquiry has actual reference');
  check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Mobile inquiry confirmation fits');
  // The local assertion script itself contains the sentinel. Inspect rendered
  // application content, while API projection is checked independently in PG.
  const content=d.body.cloneNode(true);content.querySelectorAll('script,style').forEach(node=>node.remove());
  check(!content.textContent.includes('PRIVATE_500_SENTINEL'),'Owner information never appears');
  result='PASS '+checks+' real catalog browser assertions';
 }catch(error){result='FAIL '+checks+' '+error.message}
 document.getElementById('fixtureResult').textContent=result;
 await fetch('/fixture-result',{method:'POST',headers:{'Content-Type':'text/plain'},body:result});
});
</script>""".replace("LAST_ID", LAST_ID)


@contextmanager
def real_fixture():
    from psycopg import sql
    url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
    parsed = urlparse(url)
    if parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/auto_parts_test":
        raise RuntimeError("Only isolated local PostgreSQL is allowed")
    schema = "catalog_browser_" + uuid.uuid4().hex
    report = {"event": threading.Event()}
    with patch.dict(os.environ, {"AUTO_PARTS_DATABASE_URL": url}):
        with store.connection() as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            scoped = url + ("&" if "?" in url else "?") + "options=-csearch_path%3D" + schema
            with ExitStack() as context:
                context.enter_context(patch.dict(os.environ, {
                    "AUTO_PARTS_DATABASE_URL": scoped, "AUTO_PARTS_WEBSITE_PUBLIC": "1",
                    "AUTO_PARTS_SESSION_SECRET": "isolated-catalog-browser-" * 3,
                }))
                # Only this loopback test may satisfy the external HTTPS check.
                # All real handlers, projection, storage and Origin checks run.
                context.enter_context(patch.object(website, "_public_origin_ready", return_value=True))
                store.initialize()
                settings.save({"name": "AUTOVALTA", "phone": "+37061234567", "email": "",
                               "operator_name": "Testinis vykdytojas", "territory": "Testinė teritorija",
                               "services": {"buy": True, "transport": False, "parts": True},
                               "purchase_budget": 1000, "revision": 0})
                raw = BytesIO()
                Image.new("RGB", (1600, 1000), "#265f89").save(raw, "PNG")
                photo = "/api/image/" + store.put_image(raw.getvalue(), "image/png")
                now = datetime.now(timezone.utc) - timedelta(minutes=1)
                rows = []
                for number in range(1, 501):
                    key = uuid.UUID(int=number)
                    payload = {"name": f"Bandymo detalė {number:04d}", "description": "Tik izoliuotas bandymo įrašas.",
                               "quick": 501 - number, "market": 999999, "status": "available",
                               "kind": "part", "photo": photo, "photos": [photo],
                               "cost_note": "PRIVATE_500_SENTINEL"}
                    rows.append((key, json.dumps(payload), now - timedelta(seconds=number)))
                with store.connection() as conn:
                    with conn.cursor() as cursor:
                        cursor.executemany("INSERT INTO auto_parts_inventory(id,payload,created_at) VALUES(%s,%s::jsonb,%s)", rows)

                class FixtureHandler(Handler):
                    def log_message(self, *_):
                        pass

                    def do_GET(self):
                        if self.path == "/fixture-browser":
                            source = (ROOT / "auto_parts_preview.html").read_bytes()
                            page = source.replace(b"</body>", PARENT.encode() + b"</body>", 1)
                            # Keep actual CSP / frame protection. The local
                            # assertion script runs in the real top-level page.
                            self.send_private_preview(200, page, public=True)
                        else:
                            super().do_GET()

                    def do_POST(self):
                        if self.path == "/fixture-result":
                            size = int(self.headers.get("Content-Length", "0"))
                            if not 0 < size <= 4096:
                                self.send(400, b"Invalid result", "text/plain")
                                return
                            report["result"] = self.rfile.read(size).decode("utf-8", "replace")
                            self.send(204, b"", "text/plain")
                            report["event"].set()
                        else:
                            super().do_POST()

                server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
                base = f"http://127.0.0.1:{server.server_port}"
                context.enter_context(patch.dict(os.environ, {"AUTO_PARTS_PUBLIC_ORIGIN": base}))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    yield base, report
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=3)
                    images._CACHE.clear()
        finally:
            with store.connection() as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


class RealCatalogBrowserTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "Node unavailable")
    def test_real_catalog_fixture_javascript_syntax(self):
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / "catalog-browser.js"
            script.write_text(re.search(r"<script>(.*?)</script>", PARENT, re.S).group(1), encoding="utf-8")
            run = subprocess.run([NODE, "--check", str(script)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(CHROME and os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "Isolated Chrome/PostgreSQL unavailable")
    def test_500_products_to_real_customer_inquiry_in_browser(self):
        with real_fixture() as (base, report), browser_profile() as profile, tempfile.TemporaryFile() as logs:
            browser = subprocess.Popen([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--window-size=390,1100", base + "/fixture-browser",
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
            self.assertRegex(report["result"], r"^PASS \d+ real catalog browser assertions$", report["result"])
            with store.connection() as conn:
                rows = conn.execute("SELECT payload FROM auto_parts_inquiries").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0]["item_id"], LAST_ID)
            self.assertEqual(rows[0][0]["vehicle"], "Bandymo detalė 0500")
            print(report["result"], flush=True)


if __name__ == "__main__":
    unittest.main()
