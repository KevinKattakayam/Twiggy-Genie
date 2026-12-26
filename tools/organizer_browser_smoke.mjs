// Runs against an isolated demo app using an installed, sandboxed Chrome.
import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {mkdtemp, readFile, writeFile, rm, realpath, lstat} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {setTimeout as delay} from 'node:timers/promises';

const [base, output] = process.argv.slice(2);
assert(base && output, 'Supply localhost app URL and screenshot directory');
assert(['127.0.0.1','localhost'].includes(new URL(base).hostname));
const outputInfo = await lstat(output);
const outputPath = await realpath(output);
const projectPath = await realpath('.');
assert(outputInfo.isDirectory() && !outputInfo.isSymbolicLink() &&
  outputInfo.uid === process.getuid() && (outputInfo.mode & 0o077) === 0 &&
  outputPath !== projectPath && !outputPath.startsWith(projectPath + '/'),
  'Screenshot destination must be owner-only and outside the project');
const profile = await mkdtemp(join(tmpdir(), 'twiggy-browser-'));
const chrome = spawn(process.env.TWIGGY_CHROME || 'google-chrome', [
  '--headless','--no-first-run','--disable-background-networking','--remote-debugging-port=0',
  '--user-data-dir='+profile,'about:blank',
], {stdio:'ignore'});

async function until(check) {
  for (let i=0;i<160;i++) {
    const result = await check();
    if (result) return result;
    await delay(100);
  }
  throw new Error('Browser condition timed out');
}

let ws;
let restartedServer;
try {
  const port = await until(async () => {
    try { return (await readFile(join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0]; }
    catch { return null; }
  });
  const targets = await (await fetch('http://127.0.0.1:'+port+'/json/list')).json();
  ws = new WebSocket(targets.find(target => target.type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve,reject) => {ws.onopen=resolve;ws.onerror=reject;});
  let next = 0;
  const pending = new Map();
  let interruptedApproval = false;
  let interruptedCart = false;
  ws.onmessage = ({data}) => {
    const msg = JSON.parse(data);
    if (msg.method === 'Fetch.requestPaused') {
      if (new URL(msg.params.request.url).pathname === '/api/genie/cart') interruptedCart = true;
      else interruptedApproval = true;
      void send('Fetch.failRequest',{requestId:msg.params.requestId,errorReason:'ConnectionReset'});
      return;
    }
    if (!pending.has(msg.id)) return;
    const {resolve,reject} = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(new Error(msg.error.message)); else resolve(msg.result);
  };
  const send = (method,params={}) => new Promise((resolve,reject) => {
    const id = ++next;
    pending.set(id,{resolve,reject});
    ws.send(JSON.stringify({id,method,params}));
  });
  const js = async expression => {
    const result = await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if (result.exceptionDetails) throw new Error('Browser script failed');
    return result.result.value;
  };
  const click = selector => js('document.querySelector('+JSON.stringify(selector)+').click()');
  const check = expression => until(() => js(expression));
  for (const [name,width,height] of [['desktop',1280,900],['mobile',390,844]]) {
    await send('Network.clearBrowserCookies');
    await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:name==='mobile'});
    await send('Page.navigate',{url:base+'/'});
    await check("document.readyState==='complete' && document.querySelector('#entry')");
    await check("document.querySelector('#catalog-notice').textContent.includes('Organizer-provided')");
    assert(await js('document.documentElement.scrollWidth <= innerWidth'));
    await click('#entry button[type=submit]');
    await check("!document.querySelector('#chat-panel').hidden");
    await js("document.querySelector('#spice-form [name=minimum]').value='4'; document.querySelector('#spice-form').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('1–5/5 → 4–5/5')");
    await writeFile(join(output,name+'-organizer-spice-review.png'),Buffer.from((await send('Page.captureScreenshot')).data,'base64'));
    await click('#proposal button.primary');
    await check("document.querySelector('#preferences').textContent.includes('This order listed spice 4–5/5') && document.querySelector('#count').textContent==='0'");
    await js("document.querySelector('#message').value='show food'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#composer').getAttribute('aria-busy')==='false' && document.querySelectorAll('#recommendations .card button').length>0");
    assert(await js("[...document.querySelectorAll('#recommendations .dish-result')].every(x => { const m=x.textContent.match(/Listed spice (\\d)\\/5/); return !!m && Number(m[1]) >= 4; })"));
    await js("document.querySelector('#recommendations .card button').click()");
    await check("document.querySelector('#count').textContent==='1'");
    await click('#review');
    await check("!document.querySelector('#preview').hidden");
    assert(await js("document.querySelector('#preview').textContent.includes('Availability is assumed for this simulation')"));
    assert(await js("document.querySelector('#preview').textContent.includes('listed spice 4–5/5')"));
    await writeFile(join(output,name+'-organizer-preview.png'),Buffer.from((await send('Page.captureScreenshot')).data,'base64'));
    await click('#preview .secondary');
    await check("document.querySelector('#preview').hidden");
    await click('#review-clear-spice');
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('4–5/5 → no spice requirement')");
    await writeFile(join(output,name+'-organizer-spice-removal.png'),Buffer.from((await send('Page.captureScreenshot')).data,'base64'));
    await click('#proposal button.primary');
    await check("document.querySelector('#proposal').hidden && !document.querySelector('#preferences').textContent.includes('This order listed spice') && document.querySelector('#count').textContent==='1'");
    console.log(name+' organizer spice review/search/add/preview/approved-removal passed');
  }
} finally { ws?.close(); chrome.kill(); await delay(1000); await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:200}); }
