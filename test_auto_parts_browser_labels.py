"""Test the actual browser label helper with deterministic synthetic detector inputs."""
import pathlib
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js is required for browser helper tests")
class BrowserLabelRegression(unittest.TestCase):
    def test_partial_failures_crops_and_cancelled_drafts(self):
        html = pathlib.Path(__file__).with_name("auto_parts.html").read_text(encoding="utf-8")
        start = html.index("async function collectLabelCodes(")
        end = html.index("async function offerLabelCodes(", start)
        helper = html[start:end]
        cases = r"""
const assert=require('node:assert/strict');
(async()=>{
  let closed=0,draws=0;
  const bitmap={width:4000,height:3000,close(){closed++}};
  const canvas={getContext(){return {drawImage(){
    assert.ok(canvas.width<=1800 && canvas.height<=1800);
    draws++;
  }}}};
  const a={},b={},c={};
  let result=await collectLabelCodes([a,b,c],{async detect(s){
    if(s===a)return [{rawValue:' ABC123 '},{rawValue:'ABC123'},{rawValue:'invalid'}];
    if(s===b)throw Error('decode');
    if(s===canvas&&draws===2)return [{rawValue:'12345'}];
    if(s===canvas&&draws===4)return [{rawValue:'SECOND678'}];
    return [];
  }},()=>true,async()=>bitmap,()=>canvas);
  assert.deepEqual(result.codes,['ABC123','12345','SECOND678']);
  assert.equal(draws,8);
  assert.equal(result.failed,true);
  assert.equal(closed,2);
  assert.equal(canvas.width,0);
  assert.equal(canvas.height,0);

  let calls=0;
  result=await collectLabelCodes([a,b],{async detect(){
    calls++;return [{rawValue:'12345'}];
  }},()=>calls===0,undefined,()=>canvas);
  assert.deepEqual(result.codes,[]);
  assert.equal(calls,1);

  result=await collectLabelCodes([a,b],{async detect(s){
    if(s===a)throw Error('broken');return [{rawValue:'123456'}];
  }},()=>true,null);
  assert.deepEqual(result.codes,['123456']);
  assert.equal(result.failed,true);

  result=await collectLabelCodes([a,b],{async detect(){
    return Array.from({length:20},(_,i)=>({rawValue:'CODE'+i+'00'}));
  }},()=>true,null);
  assert.equal(result.codes.length,12);
})().catch(error=>{console.error(error);process.exit(1)});
"""
        process = subprocess.run(
            ["node", "-"], input=helper + "\n" + cases,
            text=True, capture_output=True, timeout=20,
        )
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_server_codes_survive_local_scan_and_unavailable_detector(self):
        html = pathlib.Path(__file__).with_name("auto_parts.html").read_text(encoding="utf-8")
        start = html.index("async function offerLabelCodes(")
        end = html.index("// Keep normal photos", start)
        cases = r"""
const assert=require('node:assert/strict');
let admin=true,uploadGeneration=1,submissionId='draft';
const target={textContent:'existing server hints'};
const el=()=>target;
const rendered=[];
function renderLabelCodes(codes,current,failure){if(current())rendered.push({codes,failure});}
let collectLabelCodes=async()=>({codes:['LOCAL123'],failed:false});
(async()=>{
  globalThis.BarcodeDetector=class {};
  await offerLabelCodes([],1,'draft',['SERVER123']);
  assert.deepEqual(rendered.pop().codes,['SERVER123','LOCAL123']);
  assert.equal(target.textContent,'existing server hints');
  collectLabelCodes=async()=>{throw Error('decode')};
  await offerLabelCodes([],1,'draft',['SERVER123']);
  assert.deepEqual(rendered.pop().codes,['SERVER123']);
  delete globalThis.BarcodeDetector;
  await offerLabelCodes([],1,'draft',['SERVER123']);
  assert.deepEqual(rendered.pop().codes,['SERVER123']);
  await offerLabelCodes([],0,'draft',['STALE123']);
  assert.equal(rendered.length,0);
})().catch(error=>{console.error(error);process.exit(1)});
"""
        process = subprocess.run(
            ["node", "-"], input=html[start:end] + "\n" + cases,
            text=True, capture_output=True, timeout=20,
        )
        self.assertEqual(process.returncode, 0, process.stderr)


if __name__ == "__main__":
    unittest.main()
