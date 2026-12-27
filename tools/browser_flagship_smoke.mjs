// Synthetic-only browser acceptance; application and MCP remain real.
import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {mkdtemp, readFile, writeFile, realpath, lstat} from 'node:fs/promises';
import {observeExit, cleanupBrowser, finishAcceptance} from './browser_acceptance_lifecycle.mjs';
import {BrowserRequestMonitor} from './browser_request_monitor.mjs';
import {join, resolve, dirname} from 'node:path';
import {tmpdir} from 'node:os';
import {setTimeout as delay} from 'node:timers/promises';
const [base, output, database] = process.argv.slice(2);
assert(base && output && database, 'Usage: node tools/browser_flagship_smoke.mjs http://127.0.0.1:18884 PRIVATE_DIR SYNTHETIC_DB');
const origin=new URL(base);
assert(origin.protocol==='http:' && ['localhost','127.0.0.1'].includes(origin.hostname) && !origin.username && !origin.password && !origin.search && !origin.hash && origin.pathname==='/', 'Supply a loopback HTTP origin');
const directory=await realpath(output), dbPath=await realpath(database), project=await realpath('.');
assert(directory!==project && !directory.startsWith(project+'/'), 'Use a private directory outside the project');
assert(!(await lstat(output)).isSymbolicLink() && !(await lstat(database)).isSymbolicLink() && dirname(dbPath)===directory, 'Use a database directly inside the private output directory');
assert(((await lstat(output)).mode & 0o077)===0, 'The output directory must have private permissions');
const python=process.env.TWIGGY_BROWSER_PYTHON || '/tmp/twiggy-env/bin/python';
function db(action, arg='') {
  const code=`import sqlite3,json,sys\nd=sqlite3.connect(sys.argv[1]); a=sys.argv[2]\nassert d.execute('select source from catalog_provenance').fetchone()==('independent-synthetic-v1',)\nc=json.loads(d.execute('select restaurants from development_catalog where id=1').fetchone()[0])\nif a=='initial':\n assert d.execute('select count(*) from users').fetchone()[0]==0\n opts=[x for r in c if r['city']=='Mysuru' and r['open'] for x in r['dishes'] if x.get('jain_friendly') is True and x.get('available') is True and isinstance(x.get('allergens'),list) and 'peanut' not in x['allergens']]\n print(json.dumps(min(opts,key=lambda x:(x['price_paise'],x['id']))['name']))\nelif a=='state':\n u=d.execute('select max(id) from users').fetchone()[0]\n i=d.execute('select revision,state from meal_intents where user_id=?',(u,)).fetchone()\n q=d.execute('select assignment from meal_allocations where user_id=?',(u,)).fetchone()\n print(json.dumps({'intent':json.loads(i[1]) if i else None,'allocation':json.loads(q[0]) if q else None,'cart':dict(d.execute('select dish_id,quantity from cart_items where user_id=?',(u,))),'orders':d.execute('select count(*) from orders where user_id=?',(u,)).fetchone()[0]}))\nelif a=='oracle':\n from tools.connected_flagship_acceptance import db_state,oracle\n u=d.execute('select max(id) from users').fetchone()[0]; oracle(sys.argv[1],u,db_state(sys.argv[1],u)); print(json.dumps(True))\nelif a in ('disable','restore'):\n if a=='disable':\n  u=d.execute('select max(id) from users').fetchone()[0]; target=json.loads(d.execute('select assignment from meal_allocations where user_id=?',(u,)).fetchone()[0])['first']\n else: target=sys.argv[3]\n z=next(x for r in c for x in r['dishes'] if x['id']==target); z['available']=(a=='restore')\n d.execute('update development_catalog set restaurants=? where id=1',(json.dumps(c),)); d.commit(); print(json.dumps(target))`;
  const r=spawnSync(python,['-c',code,resolve(database),action,arg],{encoding:'utf8'});
  if(r.status!==0) throw Error('Synthetic database assertion failed: '+action);
  return JSON.parse(r.stdout);
}
const chosenName=db('initial');
const src=await (await fetch(base+'/api/catalog/source')).json();
assert.equal(src.source,'independent-synthetic-v1'); assert.equal(src.availability_policy,'strict');
const profile=await mkdtemp(join(tmpdir(),'twiggy-flagship-browser-'));
const chrome=spawn(process.env.TWIGGY_CHROME || 'google-chrome',['--headless','--no-first-run','--disable-background-networking','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{stdio:['ignore','ignore','pipe']});
// Only classify known launch failures; raw browser stderr may contain paths or URLs.
let launchStderr='';
chrome.stderr.on('data',chunk=>{launchStderr=(launchStderr+chunk.toString()).slice(-16384)});
const exited=observeExit(chrome);
const results={classification:'real browser and HTTP/MCP; mocked Groq intent and deterministic workflow routing; independent synthetic catalog',viewports:[],page_errors:0,failed_requests:[],expected_auth_responses:[],functional_status:'INCOMPLETE',cleanup_status:'PENDING',status:'FAIL'};
let ws, target, functionalError, sendDiagnostic, step='chrome_debug_port';
async function until(fn) { for(let i=0;i<240;i++){ const v=await fn(); if(v)return v; if(step==='chrome_debug_port' && (chrome.exitCode!==null || chrome.signalCode!==null)) throw Error('Chrome exited before creating its debugging port'); await delay(100); } throw Error('Browser condition timed out: '+step); }
try {
 const port=await until(async()=>{try{return (await readFile(join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0]}catch{return null}});
 step='debug_connection'; const tabs=await (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
 ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl);
 await new Promise((ok,fail)=>{ws.onopen=ok;ws.onerror=fail});
 let id=0; const pending=new Map(), monitor=new BrowserRequestMonitor(origin.origin,results);
 ws.onmessage=({data})=>{const m=JSON.parse(data); if(m.method==='Runtime.exceptionThrown')results.page_errors++;
   if(m.method==='Runtime.consoleAPICalled' && m.params.type==='error') results.console_errors=(results.console_errors||0)+1;
   if(m.method==='Network.requestWillBeSent')monitor.request(m.params.requestId,m.params.request);
   if(m.method==='Network.loadingFailed')monitor.failed(m.params.requestId,m.params.canceled);
   if(m.method==='Network.loadingFinished')monitor.finished(m.params.requestId);
   if(m.method==='Network.responseReceived')monitor.response(m.params.requestId,m.params.response);
   if(!pending.has(m.id))return; const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(Error(m.error.message)):p.resolve(m.result)};
 const send=(method,params={})=>new Promise((resolve,reject)=>{const n=++id;pending.set(n,{resolve,reject});ws.send(JSON.stringify({id:n,method,params}))});
 sendDiagnostic=send;
 const js=async expression=>{const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error('Browser evaluation failed');return r.result.value};
 const check=e=>until(()=>js(e));
 const click=async s=>{
   const selector=JSON.stringify(s);
   const point=await js(`(() => {const el=document.querySelector(${selector});if(!el || el.disabled)return null;el.scrollIntoView({block:'center',inline:'center'});const r=el.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;const hit=document.elementFromPoint(x,y);return r.width&&r.height&&(hit===el||el.contains(hit))?{x,y}:null})()`);
   assert(point,'The expected control is not visible or clickable: '+s);
   await send('Input.dispatchMouseEvent',{type:'mousePressed',...point,button:'left',clickCount:1});
   await send('Input.dispatchMouseEvent',{type:'mouseReleased',...point,button:'left',clickCount:1});
 };
 const screenshot=async n=>{const data=await send('Page.captureScreenshot');await writeFile(join(output,n+'.png'),Buffer.from(data.data,'base64'),{flag:'wx',mode:0o600})};
 const chat=async text=>{await click('#message');await send('Input.insertText',{text});await click('#composer button');await check("document.querySelector('#composer').getAttribute('aria-busy')==='false'")};
 await send('Runtime.enable');await send('Page.enable');await send('Network.enable');
 for(const [name,width,height] of [['desktop',1440,900],['mobile',390,844]]) {
  await send('Network.clearBrowserCookies');await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:name==='mobile'});
  const expectedProbes=results.expected_auth_responses.length+1;
  step=name+'_navigation';monitor.beginNavigation();await send('Page.navigate',{url:base+'/'});await check("document.readyState==='complete' && !document.querySelector('#onboarding').hidden");
  await until(()=>results.expected_auth_responses.length===expectedProbes);monitor.finishStartup();
  assert(await js('document.documentElement.scrollWidth <= innerWidth'));
  await send('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});await send('Input.dispatchKeyEvent',{type:'keyUp',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
  assert(await js("document.activeElement.matches(':focus-visible')"));await screenshot(name+'-entry');
  await js("document.querySelector('#entry [name=city]').value='Mysuru';document.querySelector('#entry [name=diet]').value='nonveg';document.querySelector('#entry [name=allergens]').value='peanut';document.querySelector('#entry [name=budget]').value=999");
  step=name+'_authentication';await click('#entry button[type=submit]');await check("!document.querySelector('#chat-panel').hidden");
  assert.equal(await js("fetch('/api/genie/state',{cache:'no-store'}).then(r=>r.status)"),200);
  step=name+'_intent_review';await chat('Plan three meals: vegetarian, Jain and two portions of an egg dish, under 900 total without peanuts. Lock the Jain meal to '+chosenName+'.');
  await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Proposed meals')");
  let state=db('state');assert.equal(state.intent,null);assert.deepEqual(state.cart,{});assert.equal(state.orders,0);
  assert(await js("document.querySelector('#proposal').textContent.includes('locked') && document.querySelector('#proposal').textContent.includes('selected item')"));await screenshot(name+'-intent-review');
  await click('#proposal button.primary');await check("document.querySelector('#proposal').hidden");state=db('state');assert.equal(state.intent.slots.length,3);assert.deepEqual(state.intent.slots.map(s=>s.quantity),[1,1,2]);assert(state.intent.slots[1].locked);assert.equal(state.intent.slots[2].requirements.required_kind,'egg');
  step=name+'_allocation';await chat('Find a complete basket for these meals.');await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Proposed cart:')");
  assert.deepEqual(db('state').cart,{});await screenshot(name+'-allocation-review');await click('#proposal button.primary');await check("document.querySelector('#proposal').hidden && document.querySelector('#count').textContent==='4'");
  assert.equal(db('oracle'),true);const before=db('state');assert.equal(Object.values(before.cart).reduce((a,b)=>a+b,0),4);assert.equal(before.orders,0);target=db('disable');
  step=name+'_repair';await chat('Please repair the meals after the unavailable item.');await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Proposed cart:')");
  assert.deepEqual(db('state').cart,before.cart);assert(await js("document.querySelector('#proposal').textContent.includes('locked')"));await screenshot(name+'-repair-review');
  await click('#proposal button.primary');await check("document.querySelector('#proposal').hidden && document.querySelector('#count').textContent==='4'");
  assert.equal(db('oracle'),true);const after=db('state');assert.notEqual(after.allocation.first,before.allocation.first);assert.equal(after.allocation.second,before.allocation.second);assert.equal(after.allocation.third,before.allocation.third);assert.equal(after.orders,0);
  assert.equal(await js("fetch('/api/genie/meal-intent/allocation').then(r=>r.json()).then(x=>x.status)"),'CONSISTENT');
  step=name+'_checkout';await click('#review');await check("!document.querySelector('#preview').hidden && !!document.querySelector('#preview button.primary')");
  assert(await js("document.querySelector('#preview').textContent.includes('allergens: peanut') && !document.querySelector('#preview').textContent.includes('allergens: peanut, peanut')"));await screenshot(name+'-checkout-review');
  await click('#preview button.primary');await check("!document.querySelector('#order').hidden && document.querySelector('#order').textContent.includes('SIMULATED ORDER')");
  assert.equal(db('state').orders,1);assert(await js('document.documentElement.scrollWidth <= innerWidth'));await js("document.querySelector('#order').scrollIntoView({block:'center'})");await screenshot(name+'-order');
  db('restore',target);target=null;results.viewports.push({name,width,height,status:'PASS',orders:1,overflow:false});
 }
 assert.equal(results.page_errors,0);assert.deepEqual(results.failed_requests,[]);assert.equal(results.expected_auth_responses.length,2);results.functional_status='PASS';
} catch (error) {
 functionalError=error; results.functional_status='FAIL'; results.functional_error_type=error.name || 'Error';
 results.failed_step=step; results.application_readiness='passed before browser launch';
 results.chrome_exit_code=chrome.exitCode; results.chrome_signal=chrome.signalCode;
 results.chrome_launch_diagnostic=/failed to move to new namespace|operation not permitted|no usable sandbox|zygote_host_impl/i.test(launchStderr)?'sandbox_or_namespace_failure':/error while loading shared libraries/i.test(launchStderr)?'missing_shared_library':launchStderr?'other_chrome_stderr':'no_chrome_stderr';
 if (/(?:suid|setuid) sandbox helper binary.*not configured correctly/is.test(launchStderr)) results.chrome_launch_diagnostic='setuid_sandbox_helper_misconfigured';
 if (sendDiagnostic && ws?.readyState===WebSocket.OPEN) {
   try {
     const bounded=(promise)=>Promise.race([promise,delay(3000).then(()=>{throw Error('Diagnostic timed out')})]);
     const page=await bounded(sendDiagnostic('Runtime.evaluate',{expression:"JSON.stringify({path:location.pathname==='/'?'/':'[redacted]',ready:document.readyState,onboarding:!!document.querySelector('#onboarding')&&!document.querySelector('#onboarding').hidden,chat:!!document.querySelector('#chat-panel')&&!document.querySelector('#chat-panel').hidden,proposal:!!document.querySelector('#proposal')&&!document.querySelector('#proposal').hidden})",returnByValue:true}));
     results.safe_dom=JSON.parse(page.result.value);
     const shot=await bounded(sendDiagnostic('Page.captureScreenshot'));
     await writeFile(join(output,'failure.png'),Buffer.from(shot.data,'base64'),{flag:'wx',mode:0o600});
   } catch { results.failure_capture='unavailable'; }
 }
} finally {
 await finishAcceptance({results,functionalError,cleanup:async()=>{
   let restoreError, socketError;
   if(target)try{db('restore',target)}catch(error){restoreError=error}
   if(ws)try{ws.close()}catch(error){socketError=error}
   try { await cleanupBrowser({child:chrome,exited,profile}); } catch(error) {
     if(restoreError) console.error('Synthetic disruption restoration failed.');
     if(socketError) console.error('Browser debugging connection did not close cleanly.');
     throw error;
   }
   if(restoreError)throw Object.assign(new Error('Synthetic disruption restoration failed.'),{code:'RESTORE_FAILED',cause:restoreError});
   if(socketError)throw Object.assign(new Error('Browser debugging connection did not close cleanly.'),{code:'SOCKET_CLOSE_FAILED',cause:socketError});
 },write:r=>writeFile(join(output,'browser-results.json'),JSON.stringify(r,null,2),{flag:'wx',mode:0o600})});
}
console.log(JSON.stringify(results,null,2));
