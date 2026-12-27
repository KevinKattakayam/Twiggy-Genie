// Bounded ordinary recommendation browser check, separate from flagship tests.
// Must run inside an independently established loopback-only network namespace.
import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {mkdtemp, readFile, writeFile, realpath, lstat} from 'node:fs/promises';
import {join, dirname} from 'node:path';
import {tmpdir} from 'node:os';
import {setTimeout as delay} from 'node:timers/promises';
import {observeExit, cleanupBrowser, finishAcceptance} from './browser_acceptance_lifecycle.mjs';
import {BrowserRequestMonitor} from './browser_request_monitor.mjs';

const [base, output, database]=process.argv.slice(2);
assert(base && output && database,'Usage: node tools/browser_recommendation_smoke.mjs http://127.0.0.1:18885 PRIVATE_DIR SYNTHETIC_DB');
const origin=new URL(base);
assert(origin.protocol==='http:' && ['localhost','127.0.0.1'].includes(origin.hostname) && origin.pathname==='/' && !origin.search && !origin.hash && !origin.username && !origin.password,'Loopback origin required');
const directory=await realpath(output), dbPath=await realpath(database), project=await realpath('.');
assert(directory!==project && !directory.startsWith(project+'/') && dirname(dbPath)===directory,'Private output and database required');
assert(!(await lstat(output)).isSymbolicLink() && !(await lstat(database)).isSymbolicLink() && ((await lstat(output)).mode & 0o077)===0,'Private, non-symlink output required');
const python=process.env.TWIGGY_BROWSER_PYTHON || '/tmp/twiggy-env/bin/python';
const preflight=spawnSync(python,['-m','tools.loopback_namespace_probe'],{encoding:'utf8'});
assert.equal(preflight.status,0,'Loopback isolation preflight failed');
const code=`import sqlite3,json,sys\nd=sqlite3.connect(sys.argv[1]); assert d.execute('select source from catalog_provenance').fetchone()==('independent-synthetic-v1',)\nc=json.loads(d.execute('select restaurants from development_catalog where id=1').fetchone()[0])\na=sys.argv[2]\nif a=='target':\n x=[(v,w) for r in c if r['city']=='Mysuru' and r['open'] for v in r['dishes'] for w in r['dishes'] if v.get('kind')=='veg' and w.get('kind')=='veg' and v.get('jain_friendly') is False and w.get('jain_friendly') is True and v.get('available') is True and w.get('available') is True and v.get('allergens')==[] and w.get('allergens')==[] and type(v.get('price_paise')) is int and type(w.get('price_paise')) is int and v['price_paise']+w['price_paise']<50000 and w['price_paise']*2<50000]; print(json.dumps(min(x,key=lambda z:(z[0]['price_paise']+z[1]['price_paise'],z[0]['id'],z[1]['id']))))\nelif a=='state':\n u=d.execute('select max(id) from users').fetchone()[0]; print(json.dumps({'cart':dict(d.execute('select dish_id,quantity from cart_items where user_id=?',(u,))),'orders':d.execute('select count(*) from orders where user_id=?',(u,)).fetchone()[0]}))`;
function db(action){const r=spawnSync(python,['-c',code,dbPath,action],{encoding:'utf8'});assert.equal(r.status,0,'Synthetic database assertion failed');return JSON.parse(r.stdout)}
const [target,preserved]=db('target');
assert.equal((await (await fetch(base+'/api/catalog/source')).json()).source,'independent-synthetic-v1');
const profile=await mkdtemp(join(tmpdir(),'twiggy-flagship-browser-'));
const chrome=spawn(process.env.TWIGGY_CHROME || 'google-chrome',['--headless','--no-first-run','--disable-background-networking','--disable-component-update','--disable-sync','--no-proxy-server','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{stdio:'ignore',env:{PATH:'/usr/bin:/bin',HOME:profile,TMPDIR:tmpdir()}});
const exited=observeExit(chrome);
const results={classification:'bounded Chrome/HTTP/MCP synthetic recommendation workflow',viewports:[],page_errors:0,failed_requests:[],expected_auth_responses:[],functional_status:'INCOMPLETE',cleanup_status:'PENDING',status:'FAIL',not_covered:['server restart and re-authentication']};
let ws, functionalError;
async function until(fn){for(let i=0;i<240;i++){const v=await fn();if(v)return v;await delay(100)}throw Error('Browser condition timed out')}
try {
 const port=await until(async()=>{try{return (await readFile(join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0]}catch{return null}});
 const tabs=await (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
 ws=new WebSocket(tabs.find(t=>t.type==='page').webSocketDebuggerUrl);
 await new Promise((ok,fail)=>{ws.onopen=ok;ws.onerror=fail});
 let id=0;const pending=new Map(),monitor=new BrowserRequestMonitor(origin.origin,results);
 ws.onmessage=({data})=>{const m=JSON.parse(data);if(m.method==='Runtime.exceptionThrown')results.page_errors++;
  if(m.method==='Network.requestWillBeSent')monitor.request(m.params.requestId,m.params.request);
  if(m.method==='Network.loadingFailed')monitor.failed(m.params.requestId,m.params.canceled);
  if(m.method==='Network.loadingFinished')monitor.finished(m.params.requestId);
  if(m.method==='Network.responseReceived')monitor.response(m.params.requestId,m.params.response);
  if(!pending.has(m.id))return;const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(Error(m.error.message)):p.resolve(m.result)};
 const send=(method,params={})=>new Promise((resolve,reject)=>{const n=++id;pending.set(n,{resolve,reject});ws.send(JSON.stringify({id:n,method,params}))});
 const js=async expression=>{const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error('Browser evaluation failed');return r.result.value};
 const click=async selector=>{const s=JSON.stringify(selector);const p=await js(`(()=>{const el=document.querySelector(${s});if(!el||el.disabled)return null;el.scrollIntoView({block:'center'});const r=el.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;const hit=document.elementFromPoint(x,y);return r.width&&r.height&&(hit===el||el.contains(hit))?{x,y}:null})()`);assert(p,'Control not clickable: '+selector);await send('Input.dispatchMouseEvent',{type:'mousePressed',...p,button:'left',clickCount:1});await send('Input.dispatchMouseEvent',{type:'mouseReleased',...p,button:'left',clickCount:1})};
 const screenshot=async name=>{assert(await js('document.documentElement.scrollWidth <= innerWidth'),'Document overflow: '+name);const r=await send('Page.captureScreenshot');await writeFile(join(output,name+'.png'),Buffer.from(r.data,'base64'),{flag:'wx',mode:0o600})};
 await send('Runtime.enable');await send('Page.enable');await send('Network.enable');
 for(const [name,width,height] of [['desktop',1440,900],['mobile',390,844]]){
  await send('Network.clearBrowserCookies');await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:name==='mobile'});
  const expected=results.expected_auth_responses.length+1;monitor.beginNavigation();await send('Page.navigate',{url:base+'/start'});
  await until(()=>js("document.readyState==='complete' && !document.querySelector('#onboarding').hidden"));await until(()=>results.expected_auth_responses.length===expected);monitor.finishStartup();
  await js("document.querySelector('#entry [name=city]').value='Mysuru';document.querySelector('#entry [name=diet]').value='veg';document.querySelector('#entry [name=allergens]').value='';document.querySelector('#entry [name=budget]').value=500");
  await click('#entry button[type=submit]');await until(()=>js("!document.querySelector('#chat-panel').hidden"));
  assert.equal(await js("fetch('/api/genie/state',{cache:'no-store'}).then(r=>r.json()).then(x=>x.provider)"),'demo','Scripted demo provider required');
  await click('#message');await send('Input.insertText',{text:'find vegetarian '+target.name+' without soy'});await click('#composer button');
  await until(()=>js("!!document.querySelector('#recommendations input[type=number]')"));
  assert.equal(db('state').orders,0);
  await js("document.querySelector('#recommendations input[type=number]').value='1'");await screenshot(name+'-clarification');
  await click('#recommendations form button');await until(()=>js("[...document.querySelectorAll('#recommendations button')].some(x=>x.textContent==='Review order requirements')"));
  await click('#recommendations > button');await until(()=>js("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Review order requirements')"));
  await screenshot(name+'-requirements');await click('#proposal button.primary');
  await until(()=>js("[...document.querySelectorAll('#recommendations button')].some(x=>x.textContent==='Review selection')"));
  await send('Page.reload');
  await until(()=>js("[...document.querySelectorAll('#recommendations button')].some(x=>x.textContent==='Search this request again')"));
  await screenshot(name+'-restored-draft');await click('#recommendations > button');
  await until(()=>js("[...document.querySelectorAll('#recommendations button')].some(x=>x.textContent==='Review selection')"));
  await click('#recommendations .dish-result button');await until(()=>js("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Review cart selection')"));
  await screenshot(name+'-selection');await click('#proposal button.primary');await until(()=>js("document.querySelector('#count').textContent==='1'"));
  assert.equal(db('state').cart[target.id],1);
  await click('#message');await send('Input.insertText',{text:'find vegetarian '+preserved.name+' without soy'});await click('#composer button');
  await until(()=>js("!!document.querySelector('#recommendations input[type=number]')"));await click('#recommendations form button');
  await until(()=>js("[...document.querySelectorAll('#recommendations button')].some(x=>x.textContent==='Review selection')"));
  await click('#recommendations .dish-result button');await until(()=>js("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Review cart selection')"));
  await click('#proposal button.primary');await until(()=>js("document.querySelector('#count').textContent==='2'"));
  assert.deepEqual(db('state').cart,{[target.id]:1,[preserved.id]:1});
  await click('#review');await until(()=>js("!document.querySelector('#preview').hidden && !!document.querySelector('#preview button.primary')"));
  const oldReview=await js("fetch('/api/genie/state',{cache:'no-store'}).then(r=>r.json()).then(x=>x.preview.review_id)");
  await click('#message');await send('Input.insertText',{text:'jain '+preserved.name+' under ₹500 total'});await click('#composer button');
  await until(()=>js("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Review budget')"));
  await screenshot(name+'-refinement');await click('#proposal button.primary');
  await until(()=>js("document.querySelector('#proposal').hidden && document.querySelector('#review').disabled"));
  assert.deepEqual(db('state').cart,{[target.id]:1,[preserved.id]:1});
  assert.equal(await js(`fetch('/api/genie/approve',{method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:JSON.stringify({stage:'order',review_id:${JSON.stringify(oldReview)}})}).then(r=>r.json()).then(x=>x.status)`),'REJECTED');
  await click('#repair-cart');await until(()=>js("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Preserved portions: 1')"));
  await screenshot(name+'-reconciliation');assert.deepEqual(db('state').cart,{[target.id]:1,[preserved.id]:1});
  await click('#proposal button.primary');await until(()=>js("document.querySelector('#proposal').hidden && !document.querySelector('#review').disabled"));
  assert.deepEqual(db('state').cart,{[preserved.id]:2});
  await click('#review');await until(()=>js("!document.querySelector('#preview').hidden && !!document.querySelector('#preview button.primary')"));
  const finalReview=await js("fetch('/api/genie/state',{cache:'no-store'}).then(r=>r.json()).then(x=>x.preview.review_id)");
  await screenshot(name+'-checkout');await click('#preview button.primary');await until(()=>js("location.pathname.endsWith('/confirmation') && document.querySelector('#confirmation-result').textContent.includes('No payment')"));
  assert.equal(await js(`fetch('/api/genie/approve',{method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:JSON.stringify({stage:'order',review_id:${JSON.stringify(finalReview)}})}).then(r=>r.json()).then(x=>x.status)`),'REJECTED');
  assert.equal(db('state').orders,1);assert(await js('document.documentElement.scrollWidth <= innerWidth'));await screenshot(name+'-order');results.viewports.push({name,width,height,status:'PASS'});
 }
 assert.equal(results.page_errors,0);assert.deepEqual(results.failed_requests,[]);results.functional_status='PASS';
} catch(error){functionalError=error;results.functional_status='FAIL';results.functional_error_type=error.name || 'Error'}
finally {await finishAcceptance({results,functionalError,cleanup:async()=>{if(ws)ws.close();await cleanupBrowser({child:chrome,exited,profile})},write:r=>writeFile(join(output,'recommendation-browser-results.json'),JSON.stringify(r,null,2),{flag:'wx',mode:0o600})})}
console.log(JSON.stringify(results,null,2));
