"""Deterministic owner-notification lifecycle checks; no device or network access."""
import pathlib
import shutil
import subprocess
import unittest


ROOT = pathlib.Path(__file__).resolve().parent
NODE = shutil.which("node")

HARNESS = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert').strict;
const source = fs.readFileSync(process.argv[1], 'utf8');
let checks = 0;
function check(value, label) { assert.ok(value, label); checks++; }
const flush = async () => { for (let i=0;i<12;i++) await new Promise(resolve=>setImmediate(resolve)); };
const deferred = () => { let resolve,reject; const promise=new Promise((a,b)=>{resolve=a;reject=b}); return {promise,resolve,reject}; };

function fixture(options={}) {
  const nodes=new Map(), listeners=new Map(), observations=[], hooks=options.hooks||{};
  const calls={api:[],permission:0,register:0,getRegistration:0,getSubscription:0,subscribe:0};
  const publicBytes=Uint8Array.from({length:65},(_,i)=>i+1), publicKey=Buffer.from(publicBytes).toString('base64url');
  class Element {
    constructor(id='') { this.id=id;this.hidden=false;this.disabled=false;this.textContent='';this.events={};this.style={};this.classes=new Set();this.classList={toggle:(name,on)=>{if(on)this.classes.add(name);else this.classes.delete(name)}}; }
    addEventListener(name, fn) { this.events[name]=fn; }
    click() { return this.disabled||this.hidden?Promise.resolve():Promise.resolve(this.events.click?.()); }
    append() {}
    closest() { return panel; }
    set innerHTML(value) {
      for (const match of value.matchAll(/<(\w+)([^>]*\bid="([^"]+)"[^>]*)>([\s\S]*?)<\/\1>/g)) {
        const node=new Element(match[3]);node.hidden=/\bhidden\b/.test(match[2]);node.disabled=/\bdisabled\b/.test(match[2]);node.textContent=match[4].replace(/<[^>]*>/g,'');nodes.set(node.id,node);
      }
    }
  }
  const owner=new Element('sharedAdmin'), panel=new Element(), mount=new Element('notificationSettings');
  owner.hidden=options.ownerHidden===true;panel.hidden=options.panelHidden===true;
  let activePage=options.activePage||'settings';
  owner.querySelector=selector=>selector==='[data-admin-panel="'+activePage+'"]:not([hidden])'?panel:null;
  nodes.set(owner.id,owner);nodes.set(mount.id,mount);
  const state={subscription:null,enrolled:options.enrolled===true};
  function subscription(name='fixture-new') {
    const sub={endpoint:'https://fcm.googleapis.com/fcm/send/'+name,options:{applicationServerKey:publicBytes.buffer},unsubscribed:0,
      toJSON(){return {endpoint:this.endpoint,keys:{p256dh:publicKey,auth:'c3ludGhldGljLWZpeHR1cmU'}}},
      async unsubscribe(){this.unsubscribed++;if(state.subscription===this)state.subscription=null;return true}};
    return sub;
  }
  if(options.existing)state.subscription=subscription('fixture-existing');
  const registration={pushManager:{
    async getSubscription(){calls.getSubscription++;if(hooks.getSubscription)return hooks.getSubscription();return state.subscription},
    async subscribe(data){calls.subscribe++;check(data.userVisibleOnly===true,'Only visible notifications are subscribed');const value=hooks.subscribe?await hooks.subscribe():subscription();state.subscription=value;return value}
  }};
  const notification={permission:options.permission||'default',async requestPermission(){calls.permission++;const permission=hooks.permission?await hooks.permission():'granted';notification.permission=permission;return permission}};
  const serviceWorker={
    controller:{},
    addEventListener(name,fn){listeners.set('worker:'+name,fn)},
    async getRegistration(){calls.getRegistration++;return hooks.getRegistration?hooks.getRegistration():registration},
    async register(url,data){calls.register++;check(url==='/auto_parts_notifications_sw.js'&&data.scope==='/','Only the application notification worker is registered');if(hooks.register)await hooks.register();return registration},
    get ready(){return hooks.ready?hooks.ready():Promise.resolve(registration)}
  };
  const context={console,setTimeout,clearTimeout,queueMicrotask,AbortController,atob,Uint8Array,DOMException,
    isSecureContext:options.unsupported!==true,
    document:{head:new Element(),hidden:false,getElementById:id=>nodes.get(id)||null,createElement:()=>new Element(),addEventListener:(name,fn)=>listeners.set(name,fn)},
    navigator:options.unsupported?{}:{serviceWorker},
    MutationObserver:class {constructor(fn){this.fn=fn}observe(target){observations.push({target,fn:this.fn})}},
    async fetch(url,request){
      const path=url.split('/').pop(),body=request.body?JSON.parse(request.body):undefined;
      calls.api.push({path,body,signal:request.signal});
      check(url.startsWith('/api/notifications/'),'Only same-origin notification API is called');
      if(hooks.api)await hooks.api(path,body,request);
      let value;
      if(path==='config')value={public_key:publicKey,active_devices:state.enrolled?1:0,max_devices:5};
      else if(path==='device')value={id:state.enrolled?'11111111-1111-4111-8111-111111111111':null,enabled:state.enrolled,needs_attention:false};
      else if(path==='subscribe'){state.enrolled=true;value={ok:true,id:'11111111-1111-4111-8111-111111111111',enabled:true}}
      else if(path==='unsubscribe'){state.enrolled=false;value={ok:true}}
      else if(path==='test')value={ok:true,queued:true};
      else throw Error('Unexpected API '+path);
      return {ok:true,status:200,async json(){if(hooks.json)await hooks.json(path);return value}};
    }
  };
  if(!options.unsupported){context.Notification=notification;context.PushManager=function(){};}
  context.window=context;
  vm.createContext(context);vm.runInContext(source,context,{filename:'auto_parts_notifications.js'});
  const notify=target=>queueMicrotask(()=>{for(const observer of observations)if(observer.target===target)observer.fn()});
  return {calls,nodes,state,hooks,subscription,registration,notification,context,
    node:id=>nodes.get(id),click:id=>nodes.get(id).click(),
    logout(){owner.hidden=true;notify(owner)},login(){owner.hidden=false;notify(owner)},
    showPanel(){panel.hidden=false;notify(panel)},
    apiCount:path=>calls.api.filter(x=>x.path===path).length,
    setActivePage(name){activePage=name},
    askTarget(path,source=serviceWorker.controller){let reply=null;const port={postMessage(value){reply=value},close(){}};listeners.get('worker:message')?.({source,data:{type:'autovalta-notification-target',path},ports:[port]});return reply}};
}

(async()=>{
  let name='';
  try {
    name='idle, hidden and unsupported';
    let f=fixture({ownerHidden:true});await flush();
    check(f.calls.api.length===0&&f.calls.permission===0&&f.calls.register===0,'Signed-out page never fetches device settings or requests permission');
    f.login();await flush();
    check(f.apiCount('config')===1&&!f.node('notificationEnable').disabled,'Signing in makes explicit enrollment available');
    check(f.calls.permission===0&&f.calls.register===0&&f.calls.subscribe===0,'Loading status never prompts or enrolls');
    const hidden=fixture({panelHidden:true});await flush();check(hidden.calls.api.length===0,'Hidden settings do not fetch');hidden.showPanel();await flush();check(hidden.apiCount('config')===1,'Opening settings reads state');
    f=fixture({unsupported:true});await flush();check(f.calls.api.length===0&&f.node('notificationEnable').disabled&&f.node('notificationTest').hidden,'Unsupported browsers do not call registration or notification APIs');
    f=fixture({permission:'denied'});await flush();await f.click('notificationEnable');
    check(f.calls.permission===0&&f.calls.subscribe===0&&f.node('notificationStatus').textContent.includes('užblokuoti'),'Denied permission is explained without another prompt');

    name='notification target handshake';
    f=fixture({ownerHidden:true});await flush();
    check(f.askTarget('/valdymas?skiltis=nustatymai')?.active===false,'Signed-out page never confirms a private notification target');
    f.login();await flush();
    check(f.askTarget('/valdymas?skiltis=nustatymai')?.active===true,'Visible private panel confirms its target');
    f.setActivePage('valuation');
    check(f.askTarget('/valdymas?skiltis=nustatymai')?.active===false,'A registration document never confirms a stale settings target');
    check(f.askTarget('/valdymas?skiltis=radaras')?.active===false,'Different active panel is not reused');
    f.setActivePage('radar');
    check(f.askTarget('/valdymas?skiltis=radaras')?.active===true,'Actual radar panel confirms even after in-document navigation');
    check(f.askTarget('https://evil.example/steal')?.active===false,'Unknown target is rejected');
    check(f.askTarget('/valdymas?skiltis=radaras',{})===null,'Messages from a different worker are ignored');
    check(f.calls.permission===0&&f.calls.subscribe===0,'Target queries never enroll a device');

    name='normal explicit lifecycle';
    f=fixture();await flush();await f.click('notificationEnable');
    check(f.calls.permission===1&&f.calls.register===1&&f.calls.subscribe===1&&f.apiCount('subscribe')===1,'Explicit enable enrolls once');
    const enrolled=f.state.subscription;
    check(!f.node('notificationTest').hidden&&f.node('notificationEnable').hidden,'Enabled device offers a test and disable action');
    await f.click('notificationTest');
    check(f.node('notificationStatus').textContent.includes('paruoštas siųsti'),'Queued test never claims phone delivery');
    check(Object.keys(f.calls.api.find(x=>x.path==='test').body).join(',')==='id','Test payload contains only device identifier');
    await f.click('notificationDisable');check(enrolled.unsubscribed===1&&f.apiCount('unsubscribe')===1&&!f.state.enrolled,'Disable removes server and browser subscription');

    name='logout during configuration response';
    let gate=deferred();f=fixture({hooks:{json:path=>path==='config'?gate.promise:undefined}});await flush();f.logout();await flush();gate.resolve();await flush();
    check(f.calls.getRegistration===0&&f.calls.getSubscription===0,'A late settings JSON response cannot touch browser subscription after logout');
    check(f.node('notificationStatus').textContent.includes('Atverkite nustatymus')&&!f.node('notificationDeviceNote').textContent.includes('Prijungtų'),'Logout clears private status and device counts');
    f.hooks.json=null;f.login();await flush();check(!f.node('notificationEnable').disabled,'A later login is not stuck busy');

    name='logout during browser registration lookup';
    gate=deferred();f=fixture({hooks:{getRegistration:()=>gate.promise}});await flush();f.logout();await flush();gate.resolve(f.registration);await flush();
    check(f.calls.getSubscription===0&&f.apiCount('device')===0,'Late registration cannot continue to browser or server device lookup');

    name='logout during existing subscription lookup';
    gate=deferred();f=fixture({existing:true,enrolled:true,permission:'granted',hooks:{getSubscription:()=>gate.promise}});const old=f.state.subscription;await flush();f.logout();await flush();gate.resolve(old);await flush();
    check(f.apiCount('device')===0&&old.unsubscribed===0,'Reading an old subscription neither exposes nor removes it after logout');

    name='logout during permission request and fresh login';
    gate=deferred();f=fixture({hooks:{permission:()=>gate.promise}});await flush();let running=f.click('notificationEnable');await flush();f.logout();await flush();f.login();await flush();
    check(!f.node('notificationEnable').disabled,'A new session can read state while an old permission dialog is pending');
    gate.resolve('granted');await running;await flush();
    check(f.calls.register===0&&f.calls.subscribe===0&&f.apiCount('subscribe')===0,'An old permission result never enrolls under a new session');

    name='logout during subscription creation';
    gate=deferred();f=fixture({hooks:{subscribe:()=>gate.promise}});await flush();running=f.click('notificationEnable');await flush();check(f.calls.subscribe===1,'Creation is actually pending');f.logout();await flush();const fresh=f.subscription();gate.resolve(fresh);await running;await flush();
    check(fresh.unsubscribed===1&&f.apiCount('subscribe')===0,'A newly created stale browser subscription is cleaned without a server write');

    name='logout while new subscription POST is pending';
    gate=deferred();f=fixture({hooks:{api:path=>path==='subscribe'?gate.promise:undefined}});await flush();running=f.click('notificationEnable');await flush();const postFresh=f.state.subscription;check(f.apiCount('subscribe')===1,'Server enrollment is pending');f.logout();await flush();gate.resolve();await running;await flush();
    check(postFresh.unsubscribed===1&&f.apiCount('config')===1&&f.node('notificationTest').hidden,'Late enrollment response cleans new subscription and cannot refresh or re-enable private UI');

    name='logout while reused subscription POST is pending';
    gate=deferred();f=fixture({existing:true,enrolled:false,hooks:{api:path=>path==='subscribe'?gate.promise:undefined}});const reused=f.state.subscription;await flush();running=f.click('notificationEnable');await flush();f.logout();await flush();gate.resolve();await running;await flush();
    check(reused.unsubscribed===0&&f.calls.subscribe===0,'Stale enrollment never removes a pre-existing subscription');

    name='logout while post-enrollment refresh is pending';
    gate=deferred();let configCalls=0;f=fixture({hooks:{api:path=>path==='config'&&++configCalls===2?gate.promise:undefined}});await flush();running=f.click('notificationEnable');await flush();const last=f.state.subscription;f.logout();await flush();gate.resolve();await running;await flush();
    check(last.unsubscribed===1&&f.node('notificationTest').hidden,'New subscription is also cleaned if logout happens during final refresh');

    name='old completion cannot release a newer operation';
    const oldLookup=deferred(),newRead=deferred();let reads=0;
    f=fixture({hooks:{getRegistration:()=>oldLookup.promise,api:path=>path==='config'&&++reads===2?newRead.promise:undefined}});await flush();f.logout();await flush();f.hooks.getRegistration=null;f.login();await flush();
    oldLookup.resolve(f.registration);await flush();check(f.node('notificationRefresh').disabled,'Old finally does not release a newer pending load');
    newRead.resolve();await flush();check(!f.node('notificationRefresh').disabled,'Only current load releases its controls');

    name='logout during disable';
    gate=deferred();f=fixture({existing:true,enrolled:true,permission:'granted',hooks:{api:path=>path==='unsubscribe'?gate.promise:undefined}});const existing=f.state.subscription;await flush();running=f.click('notificationDisable');await flush();f.logout();await flush();gate.resolve();await running;await flush();
    check(existing.unsubscribed===0&&f.apiCount('config')===1,'Pending disable makes no further device or server operations after logout');

    console.log('PASS '+checks+' notification lifecycle assertions');
  } catch(error) { console.error('Scenario: '+name+'\n'+error.stack);process.exitCode=1; }
})();
"""

WORKER_HARNESS = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert').strict;
const handlers=new Map(),shown=[],opened=[],navigated=[],focused=[];
let checks=0,windows=[],closed=0;
function check(value,label){assert.ok(value,label);checks++;}
const origin='https://autovalta-fixture.example';
const self={location:{origin},addEventListener:(name,fn)=>handlers.set(name,fn),skipWaiting:async()=>{},
 registration:{showNotification:async(title,options)=>shown.push({title,options})},
 clients:{claim:async()=>{},matchAll:async()=>windows,openWindow:async url=>opened.push(url)}};
class MessageChannel {
 constructor(){const first={onmessage:null,closed:false,close(){this.closed=true}};
  this.port1=first;this.port2={postMessage(value){if(!first.closed)queueMicrotask(()=>{if(!first.closed)first.onmessage?.({data:value})})},close(){}}}
}
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),{self,URL,console,MessageChannel,setTimeout,clearTimeout});
async function dispatch(name,data){const work=[];handlers.get(name)({...data,waitUntil:promise=>work.push(promise)});await Promise.all(work);}
(async()=>{
 for(const payload of [null,[],42,'bad',{url:'https://evil.example/steal',body:'X'.repeat(250),tag:'evil'},
                       {url:'//evil.example/steal',body:'fixture',tag:'autovalta-test-11111111-1111-4111-8111-111111111111'}]){
  await dispatch('push',{data:{json:()=>payload}});const notice=shown.at(-1);
  check(notice.title==='AUTOVALTA'&&notice.options.icon==='/autovalta-logo.png','Notification identity remains local and fixed');
  check(notice.options.data.url==='/valdymas?skiltis=klientai','Untrusted notification URL falls back to owner inquiries');
  check(notice.options.body.length<=180,'Displayed push text is bounded');
 }
 await dispatch('push',{data:{json:()=>({url:'/valdymas?skiltis=nustatymai',body:'Fixture test',tag:'autovalta-test-11111111-1111-4111-8111-111111111111'})}});
 check(shown.at(-1).options.data.url==='/valdymas?skiltis=nustatymai','Known settings target preserved');
 await dispatch('push',{data:{json:()=>({url:'/valdymas?skiltis=radaras',body:'BANDOMASIS radaro pranešimas',tag:'autovalta-test-11111111-1111-4111-8111-111111111111'})}});
 check(shown.at(-1).options.data.url==='/valdymas?skiltis=radaras','Radar test target preserved');
 check(shown.at(-1).options.body.includes('BANDOMASIS'),'Radar test is not a real listing alert');
 await dispatch('push',{data:{json:()=>{throw Error('Malformed fixture')}}});
 check(shown.at(-1).options.data.url==='/valdymas?skiltis=klientai','Malformed JSON has safe fallback');
 await dispatch('notificationclick',{notification:{data:{url:'https://evil.example/'},close:()=>closed++}});
 check(opened.at(-1)===origin+'/valdymas?skiltis=klientai','Click never opens an external destination');
 // A worker's creation URL may still say settings although the SPA now shows registration.
 const ownerWindow=(url,active,name)=>({url:origin+url,
   postMessage(data,ports){check(data.type==='autovalta-notification-target'&&ports.length===1,'Target query uses a private reply channel');ports[0].postMessage({active:data.path===active})},
   navigate:async url=>{navigated.push(url);throw Error('Owner form must not navigate')},focus:async()=>focused.push(name)});
 windows=[ownerWindow('/valdymas?skiltis=nustatymai','/valdymas?skiltis=vertinimas','registration')];
 const before=opened.length;
 await dispatch('notificationclick',{notification:{data:{url:'/valdymas?skiltis=nustatymai'},close:()=>closed++}});
 check(navigated.length===0&&focused.length===0&&opened.length===before+1&&opened.at(-1)===origin+'/valdymas?skiltis=nustatymai','Stale settings creation URL never steals the registration tab');
 windows.push(ownerWindow('/valdymas?skiltis=vertinimas','/valdymas?skiltis=nustatymai','settings'));
 await dispatch('notificationclick',{notification:{data:{url:'/valdymas?skiltis=nustatymai'},close:()=>closed++}});
 check(navigated.length===0&&focused.join(',')==='settings'&&opened.length===before+1,'Confirmed visible target is focused despite stale creation URL');
 windows=[{url:'https://evil.example/valdymas',navigate:async()=>{throw Error('Foreign window must not navigate')},focus:async()=>{}}];
 await dispatch('notificationclick',{notification:{data:{url:'/valdymas?skiltis=klientai'},close:()=>closed++}});
 check(opened.at(-1)===origin+'/valdymas?skiltis=klientai','Foreign windows are ignored');
 windows=[{...ownerWindow('/valdymas?skiltis=nustatymai','/valdymas?skiltis=nustatymai','closed'),focus:async()=>{throw Error('Closed fixture window')}}];
 await dispatch('notificationclick',{notification:{data:{url:'/valdymas?skiltis=nustatymai'},close:()=>closed++}});
 check(opened.at(-1)===origin+'/valdymas?skiltis=nustatymai','Closed owner window falls back to opening the intended local page');
 windows=[{url:origin+'/valdymas?skiltis=radaras',postMessage(){},focus:async()=>{throw Error('Unresponsive document must not be focused')}}];
 await dispatch('notificationclick',{notification:{data:{url:'/valdymas?skiltis=radaras'},close:()=>closed++}});
 check(opened.at(-1)===origin+'/valdymas?skiltis=radaras','Radar test opens private radar in a fresh window');
 check(closed===6,'Notification closes on each click');
 console.log('PASS '+checks+' notification worker assertions');
})().catch(error=>{console.error(error.stack);process.exitCode=1});
"""


@unittest.skipUnless(NODE, "Node unavailable")
class NotificationUiTests(unittest.TestCase):
    def test_syntax_and_session_permission_races(self):
        script = ROOT / "auto_parts_notifications.js"
        syntax = subprocess.run([NODE, "--check", str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        run = subprocess.run([NODE, "-e", HARNESS, str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        self.assertRegex(run.stdout, r"PASS \d+ notification lifecycle assertions")
        print(run.stdout.strip(), flush=True)

    def test_worker_target_allowlist_and_malformed_payloads(self):
        script = ROOT / "auto_parts_notifications_sw.js"
        syntax = subprocess.run([NODE, "--check", str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        run = subprocess.run([NODE, "-e", WORKER_HARNESS, str(script)], capture_output=True, text=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        self.assertRegex(run.stdout, r"PASS \d+ notification worker assertions")
        print(run.stdout.strip(), flush=True)


if __name__ == "__main__":
    unittest.main()
