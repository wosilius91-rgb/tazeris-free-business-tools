"""Client-side regression tests for valuation state and evidence keys."""
import pathlib
import re
import shutil
import subprocess
import unittest

ROOT=pathlib.Path(__file__).resolve().parent
NODE=shutil.which("node")

@unittest.skipUnless(NODE,"Node unavailable")
class ValuationClientTests(unittest.TestCase):
    def test_legacy_archive_does_not_offer_unverified_valuation(self):
        html=(ROOT/"auto_parts.html").read_text(encoding="utf-8")
        archive=html.split('<details id="localArchive" hidden>',1)[1].split('</script>',1)[0]
        self.assertIn('Vietinis istorinis archyvas',archive)
        self.assertIn('<section id="inventory">',archive)
        self.assertIn("localStorage.getItem('tazeris-parts-v1')",archive)
        self.assertIn("localStorage.setItem('tazeris-parts-v1'",archive)
        self.assertIn('id="exportInventory"',archive)
        self.assertIn('id="importInventory"',archive)
        for unsafe in ('data-page="estimate"','id="photo"','id="save"','vit-gpt2-image-captioning',"fetch('/prices?q="):
            self.assertNotIn(unsafe,archive)
        self.assertIn('id="sharedCommit"',html)

    def test_private_draft_refresh_and_source_keys(self):
        html=(ROOT/"auto_parts.html").read_text(encoding="utf-8")
        scripts=re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>",html,re.S)
        self.assertTrue(scripts)
        for script in scripts:
            run=subprocess.run([NODE,"--check"],input=script,capture_output=True,text=True,timeout=10)
            self.assertEqual(run.returncode,0,run.stderr)
        snippets=[]
        for name in ("canApplyPhotoResult","safeSourceUrl","comparableKey","approvalCostFields"):
            m=re.search(r"^function "+name+r"\(.*?^\}",html,re.M|re.S)
            self.assertIsNotNone(m)
            snippets.append(m.group())
        checks="""
const assert=require('node:assert/strict');
assert.deepEqual(approvalCostFields('car','',''),{kind:'car'});
assert.deepEqual(approvalCostFields('car','0','2026-12-03'),{kind:'car',purchase_cost:'0.00',purchased_on:'2026-12-03'});
assert.deepEqual(approvalCostFields('part','12,34','2026-12-03'),{kind:'part',purchase_cost:'12.34',purchased_on:'2026-12-03'});
for(const v of ['-2','1e3','1.999','1000001'])assert.throws(()=>approvalCostFields('car',v,'2026-12-03'));
assert.throws(()=>approvalCostFields('car','20',''));
assert.throws(()=>approvalCostFields('other','',''));
const waiting={id:'a',g:2,name:'',description:''};
const current={...waiting,busy:false,activeSearch:null};
const ready={id:'a',status:'ready'};
assert.equal(canApplyPhotoResult(waiting,ready,current),true);
assert.equal(canApplyPhotoResult(waiting,{...ready,status:'needs_review'},current),true);
for(const changed of [{id:'b'},{g:3},{name:'OEM'},{description:'changed'},{busy:true},{activeSearch:{id:'a'}}]){
  assert.equal(canApplyPhotoResult(waiting,ready,{...current,...changed}),false);
}
for(const status of ['pending','rejected','completed'])assert.equal(canApplyPhotoResult(waiting,{...ready,status},current),false);
assert.equal(canApplyPhotoResult(waiting,{...ready,id:'b'},current),false);
assert.equal(comparableKey('https://autoplius.lt/skelbimai/bmw-123.html'),comparableKey('https://m.autoplius.lt/skelbimai/bmw-123.html?utm_source=x'));
assert.throws(()=>comparableKey('https://autoplius.lt/skelbimai/naudoti-automobiliai'));
assert.equal(comparableKey('https://rrr.lt/autodalis/abc123-radio'),comparableKey('https://rrr.lt/en/used-part/ABC123-radio-cd'));
assert.equal(comparableKey('https://www.example.co.uk/products/radio?utm_source=x'),comparableKey('https://example.co.uk/products/radio'));
assert.equal(comparableKey('https://www.ebay.com/itm/123456789012'),comparableKey('https://www.ebay.de/itm/sepura/123456789012?lang=de'));
assert.equal(comparableKey('https://example.com/product?id=12&lang=lt'),comparableKey('https://example.com/product?id=12&lang=en'));
assert.notEqual(comparableKey('https://example.com/product?id=12'),comparableKey('https://example.com/product?id=13'));
for(const url of ['javascript:alert(1)','http://example.com/item','https://127.0.0.1/item','https://localhost/item','https://foo.local/item','https://example.com/','https://user:pass@example.com/item','https://example.com/search/item','https://example.com/product?url=https://other.com/item','https://example.com/a%5Cb','https://www.ebay.com/sch/sepura'])assert.throws(()=>comparableKey(url));
"""
        run=subprocess.run([NODE,"-"],input="\n".join(snippets)+"\n"+checks,capture_output=True,text=True,timeout=10)
        self.assertEqual(run.returncode,0,run.stderr)
