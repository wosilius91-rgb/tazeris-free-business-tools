"""Large-catalog browser behavior with delayed/failing synthetic API responses."""
import pathlib
import re
import subprocess
import tempfile
import threading
import unittest

from test_auto_parts_website import CHROME, NODE, fixture_server
from test_auto_parts_recognition_ui import browser_profile


PARENT = r"""<!doctype html><meta charset="utf-8"><title>500 fixture items</title>
<style>body{margin:0}iframe{display:block;width:390px;height:850px;border:0}</style>
<div id="result">RUNNING</div><iframe id="site" src="/svetaine/dalys?fixture=large&preke=000001f4-0000-4000-8000-000000000000"></iframe>
<script>
const frame=document.getElementById('site'),result=document.getElementById('result');
let started=false,checks=0,w,d;
const id=n=>n.toString(16).padStart(8,'0')+'-0000-4000-8000-000000000000';
const $=name=>d.getElementById(name),wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
function check(ok,label){if(!ok)throw Error(label);checks++}
async function until(fn,label){for(let i=0;i<140;i++){if(fn())return;await wait(30)}throw Error('Timeout: '+label+'; catalogue='+$('status')?.textContent+'; modal='+$('modalTitle')?.textContent+'; errors='+w.__errors?.join(';'))}
function input(name,value){$(name).value=value;$(name).dispatchEvent(new w.Event(name==='search'?'input':'change',{bubbles:true}))}
function route(n){w.history.pushState(null,'','/svetaine/dalys?preke='+id(n));w.dispatchEvent(new w.PopStateEvent('popstate'))}
async function idle(count,label){await until(()=>!$('refresh').disabled&&$('cards').querySelectorAll('article').length===count,label)}
async function reset(){input('search','');input('kind','all');input('sort','default');await idle(24,'reset first page')}
async function close(){if($('modal').open)$('close').click();await until(()=>!$('modal').open,'close detail')}
frame.addEventListener('load',async()=>{
 if(started)return;started=true;
 try{
  w=frame.contentWindow;d=w.document;
  await until(()=>$('modalTitle').textContent==='Retas testinis žibintas'&&!!$('itemInquiry')&&!$('refresh').disabled,'unloaded product 500 and first page');
  check($('cards').querySelectorAll('article').length===24&&$('status').textContent.includes('24 iš 500'),'Initial catalogue renders 24 of 500, never all rows');
  check(!$('cards').querySelector('[data-item-id="'+id(500)+'"]'),'Deep-linked product is outside initial page');
  check(w.__pageReads.length===1&&w.__detailReads.length===1&&w.__detailReads[0].url.endsWith(id(500)),'Unloaded product uses dedicated endpoint without fetching remaining pages');
  check($('modalBody').querySelector('.detailprice').textContent.includes('1,00'),'Product 500 has its own real fixture price');
  const preview=$('modalBody').querySelector('.gallery img');
  check(preview.getAttribute('src').endsWith('?w=480')&&preview.getAttribute('srcset').includes('?w=960 2x'),'Detail uses bounded responsive photo previews');
  $('modalBody').querySelector('.photo-open').click();check($('lbImage').getAttribute('src')==='/api/image/'+'a'.repeat(64),'Lightbox still requests exact full original');
  $('lbNext').click();check($('lbImage').getAttribute('src')==='/api/image/'+'b'.repeat(64),'Next zoomed image also uses exact full original');$('lbClose').click();await close();
  check(d.querySelector('.brand img').getAttribute('src')==='/autovalta-logo.webp?w=260'&&d.querySelector('.brand img').srcset.includes('520w'),'Header uses scaled original-logo variants');

  const first=$('cards').firstElementChild,reads=w.__pageReads.length;
  w.__holdNextPage=true;$('loadMore').click();await until(()=>w.__heldPages.length===1,'held second page');
  check($('loadMore').disabled&&$('cards').children.length===24&&$('cards').firstElementChild===first,'Loading more keeps original cards and locks duplicate clicks');
  $('loadMore').click();check(w.__pageReads.length===reads+1,'Second click never creates duplicate page request');
  w.__heldPages[0].resolve();await idle(48,'second page');
  check($('cards').firstElementChild===first&&$('status').textContent.includes('48 iš 500'),'24 to 48 appends nodes without replacing first page');
  check(w.__pageReads.at(-1).params.cursor==='fixture:24','Next page sends returned opaque cursor');
  w.__pageFailureOnce=true;$('loadMore').click();await until(()=>!$('refresh').disabled,'failed next page');
  check($('cards').children.length===48&&$('cards').firstElementChild===first,'Transient next-page error preserves all loaded cards');
  check($('loadMore').textContent==='Bandyti dar kartą'&&$('status').textContent.includes('nepavyko'),'Next-page failure has a real retry action');
  $('loadMore').click();await idle(72,'retry third page');
  check(new Set(Array.from($('cards').children,x=>x.dataset.itemId)).size===72,'Retry never duplicates previously rendered products');
  w.__badCursorOnce=true;$('loadMore').click();await until(()=>!$('refresh').disabled,'expired cursor');
  check($('cards').children.length===72&&$('loadMore').textContent==='Atnaujinti katalogą','Expired cursor preserves cards and asks for a fresh first page');
  $('loadMore').click();await idle(24,'cursor recovery');

  const beforeSearch=w.__pageReads.length;input('search','Ret');input('search','Reta');input('search','Retas');
  await idle(1,'global search beyond first page');
  check(w.__pageReads.length===beforeSearch+1,'Rapid search inputs are debounced to one request');
  check($('cards').firstElementChild.dataset.itemId===id(500)&&$('status').textContent.includes('1 iš 1'),'Search finds product 500 across the entire catalogue');
  check(w.__pageReads.at(-1).params.q==='Retas'&&$('loadMore').hidden,'Server receives search and hides unnecessary pagination');
  input('kind','car');await idle(0,'combined global filter');
  check($('cards').querySelector('.empty')&&$('cards').textContent.includes('pagal šią paiešką'),'No-match state explains combined filters');
  $('cards').querySelector('.empty button').click();await idle(24,'clear filters');
  input('sort','low');await idle(24,'global low sort');
  check($('cards').firstElementChild.dataset.itemId===id(500),'Low price sorts the complete catalogue, including unseen products');
  input('sort','high');await idle(24,'global high sort');check($('cards').firstElementChild.dataset.itemId===id(1),'High price sorts globally');
  input('kind','car');input('sort','low');await idle(24,'global car sort');check($('cards').firstElementChild.dataset.itemId===id(496)&&$('status').textContent.includes('iš 100'),'Combined category and price sort applies to all 100 fixture cars');

  await reset();let held=w.__heldPages.length;w.__holdNextPage=true;input('search','Testinė prekė 001');await until(()=>w.__heldPages.length===held+1,'old slow query');const oldSearch=w.__heldPages.at(-1);
  input('search','Retas');await idle(1,'new query wins');
  check(oldSearch.signal.aborted,'Changing query aborts obsolete transport');oldSearch.resolve();await wait(40);
  check($('cards').children.length===1&&$('cards').firstElementChild.dataset.itemId===id(500)&&$('status').textContent.includes('1 iš 1'),'Late successful old query cannot overwrite current results or totals');
  await reset();held=w.__heldPages.length;w.__holdNextPage=true;$('loadMore').click();await until(()=>w.__heldPages.length===held+1,'old next page');const oldMore=w.__heldPages.at(-1);
  input('search','Retas');await idle(1,'query while more pending');check(oldMore.signal.aborted,'Filter change aborts an in-flight next page');oldMore.resolve();await wait(40);
  check($('cards').children.length===1&&$('cards').firstElementChild.dataset.itemId===id(500),'Old next page never appends into a new filter');

  input('search','NO MATCH');await idle(0,'empty filter before independent links');
  let detailHeld=w.__heldDetails.length;w.__holdNextDetail=true;route(499);await until(()=>w.__heldDetails.length===detailHeld+1,'old slow detail');const oldDetail=w.__heldDetails.at(-1);
  route(500);await until(()=>$('modalTitle').textContent==='Retas testinis žibintas'&&!!$('itemInquiry'),'new detail wins');
  check(oldDetail.signal.aborted&&$('search').value==='NO MATCH'&&$('cards').querySelectorAll('article').length===0,'Direct link is independent of page/filter and aborts previous detail');
  oldDetail.resolve();await wait(40);check($('modalTitle').textContent==='Retas testinis žibintas','Late old detail cannot replace the selected product');
  await close();detailHeld=w.__heldDetails.length;w.__holdNextDetail=true;route(498);await until(()=>w.__heldDetails.length===detailHeld+1,'detail before navigation');const abandoned=w.__heldDetails.at(-1);
  d.querySelector('[data-view="home"]').click();check(abandoned.signal.aborted&&!$('modal').open,'Leaving catalogue closes and cancels detail');abandoned.resolve();await wait(40);check(!$('modal').open&&!d.querySelector('[data-page="home"]').hidden,'Late detail cannot reopen itself over another page');
  check($('featured').querySelector('[data-item-id="'+id(1)+'"]'),'Home featured stock is independent of a zero-result filter');

  d.querySelector('[data-view="parts"]').click();await reset();
  for(const item of w.__stock.slice(0,24))item.status='sold';$('refresh').click();await idle(24,'sold first page');
  check($('cards').firstElementChild.dataset.itemId===id(1)&&$('cards').firstElementChild.textContent.includes('PARDUOTA'),'Newest order preserved even when first page is sold');
  check($('featured').querySelector('[data-item-id="'+id(25)+'"]'),'Home selects an available product outside the first sold page');

  const realTimer=w.setTimeout;w.setTimeout=(fn,ms,...args)=>realTimer(fn,ms===20000?40:ms,...args);w.__honorAbort=true;w.__holdNextPage=true;const savedFirst=$('cards').firstElementChild;$('refresh').click();
  await until(()=>!$('refresh').disabled&&$('status').textContent.includes('sulaukti'),'request timeout');
  check($('cards').children.length===24&&$('cards').firstElementChild===savedFirst,'Timeout keeps last loaded cards and unlocks retry');w.setTimeout=realTimer;w.__honorAbort=false;
  $('refresh').click();await idle(24,'timeout recovery');

  detailHeld=w.__heldDetails.length;w.__holdNextDetail=true;route(500);await until(()=>w.__heldDetails.length===detailHeld+1,'detail before session expiry');const latePrivate=w.__heldDetails.at(-1);
  w.__pageUnauthorized=true;$('refresh').click();await until(()=>$('status').textContent.includes('Sesija baigėsi'),'expired session');
  check(latePrivate.signal.aborted&&$('cards').querySelectorAll('article').length===0&&!$('featured').querySelector('img')&&!$('modalBody').querySelector('img'),'401 removes private list, featured and product images and aborts pending detail');
  latePrivate.resolve();await wait(40);check(!$('modalBody').querySelector('img')&&$('modalTitle').textContent.includes('Prisijunkite'),'Late private response cannot restore content after 401');
  check($('inquiryFields').disabled&&Array.from(d.querySelectorAll('[data-service]')).every(node=>node.disabled),'Expired private session disables inquiry actions');

  for(const size of [320,390]){frame.style.width=size+'px';await wait(30);check(d.documentElement.scrollWidth<=d.documentElement.clientWidth+2,'Pagination and session message fit '+size)}
  check(w.__writes.length===0&&w.__unexpected===0&&w.__errors.length===0,'Large catalogue browsing never writes data or causes JS errors');
  result.textContent='PASS '+checks+' paginated browser assertions';
 }catch(error){result.textContent='FAIL '+checks+' '+error.message;console.error(error)}
 finally{await fetch('/test-result',{method:'POST',body:result.textContent})}
});
</script>"""


class CatalogBrowserTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "Node unavailable")
    def test_harness_syntax(self):
        script = re.search(r"<script>(.*?)</script>", PARENT, re.S).group(1)
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "fixture.js"
            path.write_text(script)
            run = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(CHROME, "Chromium unavailable")
    def test_500_products_failure_recovery_and_async_races(self):
        report = {"event": threading.Event()}
        with fixture_server(report, {"/test-pagination": PARENT}) as base, browser_profile() as profile, tempfile.TemporaryFile() as logs:
            browser = subprocess.Popen([
                CHROME, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                "--no-first-run", "--disable-background-networking", f"--user-data-dir={profile}",
                "--window-size=1600,1000", base + "/test-pagination",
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
            self.assertRegex(report["result"], r"^PASS \d+ paginated browser assertions$", report["result"])
            self.assertGreaterEqual(int(report["result"].split()[1]), 40)
            print(report["result"], flush=True)


if __name__ == "__main__":
    unittest.main()
