// Runs against an isolated demo app using an installed, sandboxed Chrome.
import assert from 'node:assert/strict';
import {spawn, spawnSync} from 'node:child_process';
import {mkdtemp, readFile, writeFile, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {setTimeout as delay} from 'node:timers/promises';

const [base, output] = process.argv.slice(2);
assert(base && output, 'Supply localhost app URL and screenshot directory');
assert(['127.0.0.1','localhost'].includes(new URL(base).hostname));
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
  async function approveWithKeyboard() {
    await check(`(() => {
      const button = document.querySelector('#preview button.primary');
      const bounds = button.getBoundingClientRect();
      return document.activeElement === button && bounds.top >= 0 && bounds.bottom <= innerHeight;
    })()`);
    await send('Input.dispatchKeyEvent',{type:'keyDown',key:' ',code:'Space',windowsVirtualKeyCode:32});
    await send('Input.dispatchKeyEvent',{type:'keyUp',key:' ',code:'Space',windowsVirtualKeyCode:32});
  }
  const screenshot = async name => writeFile(join(output,name+'.png'),Buffer.from((await send('Page.captureScreenshot')).data,'base64'));
  const username = 'chrome_' + Date.now();
  const password = 'synthetic-browser-password';
  for (const [name,width,height] of [['desktop',1280,900],['mobile',390,844]]) {
    await send('Network.clearBrowserCookies');
    await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile: name==='mobile'});
    await send('Page.navigate',{url:base+'/'});
    await check("document.readyState==='complete' && !!document.querySelector('#entry')");
    assert(await js("document.querySelector('.welcome-chat').textContent.includes('Example prompt') && !!document.querySelector('.welcome-signin')"));
    await send('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
    await send('Input.dispatchKeyEvent',{type:'keyUp',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
    assert(await js("document.activeElement.matches(':focus-visible') && getComputedStyle(document.activeElement).outlineStyle!=='none'"));
    assert(await js('document.documentElement.scrollWidth <= innerWidth'));
    await screenshot(name+'-entry');
    // An explicit synthetic location makes demo ETA observable without
    // assuming the guest's real position or weakening the request.
    await click('#entry [name=use_demo_location]');
    await click('#entry button[type=submit]');
    await check("!document.querySelector('#chat-panel').hidden && !document.querySelector('#location-mode').hidden");
    await js("document.querySelector('#message').value='Find vegetarian food without peanuts under ₹425 within 25 minutes and spicy'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#messages').textContent.includes('whole order or for each dish') && document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    await js("document.querySelector('#message').value='total'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Spice data is unavailable')");
    await click('#proposal button.primary');
    await check("document.querySelector('#proposal').textContent.includes('Spice information unavailable')");
    await click('#proposal button.primary');
    await check("document.querySelector('#recommendations').textContent.includes('Demo ETA 14 min')");
    assert(await js("document.activeElement.id === 'recommendations' && document.querySelector('#count').textContent === '0' && document.querySelector('#order').hidden && !document.querySelector('#recommendations').textContent.includes('Groundnut curry')"));
    await screenshot(name+'-demo-eta-results');
    await send('Network.clearBrowserCookies');
    await send('Page.navigate',{url:base+'/'});
    await check("document.readyState==='complete' && !!document.querySelector('#entry') && !document.querySelector('#onboarding').hidden");
    if (name === 'desktop') {
      await js(`document.querySelector('#credentials [name=username]').value=${JSON.stringify(username)};
        document.querySelector('#credentials [name=password]').value=${JSON.stringify(password)}`);
      await click('#signup-toggle');
      await js("document.querySelector('#profile-form [name=address]').value='Sample delivery address'; document.querySelector('#profile-form [name=allergens]').value='peanut'");
      await click('#profile-submit');
      await check("document.querySelector('#status').textContent.includes('Try signing in')");
      await js(`document.querySelector('#credentials [name=password]').value=${JSON.stringify(password)}`);
      await click('#credentials button[type=submit]');
    } else {
      await js("document.querySelector('#entry [name=budget]').value=150");
      await click('#entry button');
    }
    await check("!!document.querySelector('#chat-panel') && !document.querySelector('#chat-panel').hidden");
    assert(await js("document.body.classList.contains('in-session') && document.querySelector('#session-label').textContent.length > 0 && getComputedStyle(document.querySelector('.welcome-chat')).display === 'none'"));
    await click('.quick-prompts button');
    assert(await js("document.activeElement.id === 'message' && document.querySelector('#message').value === 'Show me food'"));
    await screenshot(name+'-chat-ready');
    await js("document.querySelector('#message').value='Keep it under ₹300'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#messages').textContent.includes('whole order or for each dish')");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    assert(await js("document.querySelector('#proposal').hidden && document.querySelector('#count').textContent === '0'"));
    await js("document.querySelector('#message').scrollIntoView({block:'center'})");
    assert(await js("(() => { const el=document.querySelector('#message'), r=el.getBoundingClientRect(); return document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)===el; })()"));
    await screenshot(name+'-budget-scope-question');
    await js("document.querySelector('#message').value='total'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('₹299.99')");
    await click('#proposal button.secondary');
    await check("document.querySelector('#proposal').hidden");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    await js("document.querySelector('#message').value='find paneer under ₹300'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false' && document.querySelector('#messages').textContent.split('whole order or for each dish').length >= 3");
    await js("document.querySelector('#message').value='total'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('₹299.99')");
    assert(await js("document.querySelector('#proposal').textContent.includes('search dish name “paneer”') && document.querySelector('#proposal').textContent.includes('quantity: 1')"));
    await click('#proposal button.primary');
    await check("document.querySelector('#status').textContent.includes('Search complete') && document.querySelector('#recommendations').textContent.includes('Paneer rice bowl')");
    assert(await js("document.querySelector('#recommendations .dish-result').textContent.includes('Listed allergens: milk') && document.querySelector('#recommendations .dish-result').textContent.includes('item price')"));
    assert(await js("document.querySelector('#count').textContent === '0' && document.querySelector('#order').hidden"));
    await screenshot(name+'-scope-continuation');
    await js(`document.querySelector('#budgets [name=whole]').value='${name === 'desktop' ? 500 : 150}'; document.querySelector('#budgets').requestSubmit()`);
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Whole-order budget')");
    await click('#proposal button.primary');
    await check("document.querySelector('#proposal').hidden && document.querySelector('#status').textContent.includes('Budgets updated')");
    await js("document.querySelector('#message').value='Under ₹300'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#messages').textContent.split('whole order or for each dish').length >= 4");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    await js("document.querySelector('#message').value='per dish'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Per-dish budget: None → ₹299.99')");
    await click('#proposal button.secondary');
    await check("document.querySelector('#proposal').hidden");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    await js("document.querySelector('#message').value='vegetarian paneer under ₹300 total'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#messages').textContent.includes('If approved, I will search')");
    assert(await js("document.querySelector('#proposal').textContent.includes('diet: veg')"));
    assert(await js("document.querySelector('#count').textContent === '0'"));
    await click('#proposal button.primary');
    await check("document.querySelector('#status').textContent.includes('Search complete') && document.querySelector('#recommendations').textContent.includes('Paneer rice bowl')");
    assert(await js("document.querySelector('#count').textContent === '0' && document.querySelector('#order').hidden"));
    await screenshot(name+'-mixed-continuation');
    await js("document.querySelector('#message').value='something spicy under ₹300 total within 30 minutes no peanuts vegetarian'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Spice data is unavailable')");
    assert(await js("document.querySelector('#proposal').textContent.includes('exclude: peanut') && document.querySelector('#proposal').textContent.includes('ETA at most 30 min') && document.querySelector('#count').textContent === '0'"));
    await click('#proposal button.primary');
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Spice information unavailable')");
    assert(await js("document.activeElement.matches('#proposal button.primary') && document.querySelector('#count').textContent === '0' && !document.querySelector('#recommendations').textContent.includes('Paneer rice bowl')"));
    await screenshot(name+'-spice-choice');
    await click('#proposal button.primary');
    await check("document.querySelector('#status').textContent.includes('Search without a spice requirement complete')");
    assert(await js("document.querySelector('#recommendations').textContent.includes('ETA') && document.querySelector('#count').textContent === '0' && document.querySelector('#order').hidden && document.documentElement.scrollWidth <= innerWidth"));
    await screenshot(name+'-combined-no-eta');
    await click('#review-clear-eta');
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('no ETA limit')");
    await click('#proposal button.primary');
    await check("document.querySelector('#proposal').hidden && !document.querySelector('#preferences').textContent.includes('ETA limit')");
    await check("[...document.querySelectorAll('#order-restriction-controls button')].some(b => b.textContent.includes('peanut'))");
    await js("[...document.querySelectorAll('#order-restriction-controls button')].find(b => b.textContent.includes('peanut')).click()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Profile allergen exclusions still apply')");
    await screenshot(name+'-restriction-review');
    await click('#proposal button.secondary');
    await check("document.querySelector('#proposal').hidden && document.querySelector('#preferences').textContent.includes('This order excludes: peanut')");
    await js("document.querySelector('#message').value='Remove the groundnut exclusion for this order.'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('current-order peanut exclusion') && document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    assert(await js("document.querySelector('#proposal').textContent.includes('Effective diet:')"));
    await screenshot(name+'-chat-restriction-review');
    await send('Fetch.enable',{patterns:[{urlPattern:'*/api/genie/proposals/apply',requestStage:'Response'}]});
    await click('#proposal button.primary');
    await check("!document.querySelector('#contract-recovery').hidden && document.querySelector('#status').textContent.includes('may still be in flight')");
    assert(await js("document.querySelector('#contract-recovery h2').getBoundingClientRect().top >= document.querySelector('#status').getBoundingClientRect().bottom"));
    await screenshot(name+'-contract-outcome-unknown');
    await send('Fetch.disable');
    await click('#contract-recovery button');
    await check("document.querySelector('#contract-recovery').hidden && document.querySelector('#status').textContent.includes('applied')");
    assert(await js("!document.querySelector('#preferences').textContent.includes('This order excludes: peanut') && document.querySelector('#count').textContent === '0'"));
    await screenshot(name+'-restriction-recovered');
    await js(`document.querySelector('#budgets [name=whole]').value='${name === 'desktop' ? 500 : 150}'; document.querySelector('#budgets').requestSubmit()`);
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Whole-order budget')");
    await click('#proposal button.primary');
    await check("document.querySelector('#proposal').hidden && document.querySelector('#status').textContent.includes('Budgets updated')");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    await js("document.querySelector('#message').value='₹200 each, but ₹500 for everything'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Per-dish budget: None → ₹200')");
    assert(await js("document.querySelector('#proposal').textContent.includes('₹500') && document.querySelector('#count').textContent === '0'"));
    await screenshot(name+'-chat-budget-review');
    await click('#proposal button.secondary');
    await check("document.querySelector('#proposal').hidden && !document.querySelector('#preferences').textContent.includes('Per dish')");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    if (name === 'desktop') {
      await js("document.querySelector('#message').value='under ₹400'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#messages').textContent.split('whole order or for each dish').length >= 5 && document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
      await js("fetch('/api/genie/cart', {method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:JSON.stringify({dish_id:'d4'})})");
      await js("document.querySelector('#message').value='total'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#messages').textContent.includes('Cart or activity changed') && document.querySelector('#count').textContent === '1'");
      assert(await js("document.querySelector('#proposal').hidden"));
      await js("document.querySelector('.qty button:first-child').click()");
      await check("document.querySelector('#count').textContent === '0' && document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
      await js("document.querySelector('#message').value='₹300 per dish'; document.querySelector('#composer').requestSubmit()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal button.primary')");
      await js("fetch('/api/genie/cart', {method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:JSON.stringify({dish_id:'d4'})})");
      await click('#proposal button.primary');
      await check("document.querySelector('#status').textContent.includes('changed') && document.querySelector('#count').textContent === '1'");
      assert(await js("!document.querySelector('#preferences').textContent.includes('Per dish')"));
      await js("document.querySelector('.qty button:first-child').click()");
      await check("document.querySelector('#count').textContent === '0'");
    }
    await js("document.querySelector('#message').value='Each dish at most ₹300'; document.querySelector('#composer').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Per-dish budget: None → ₹300')");
    await click('#proposal button.primary');
    await check("document.querySelector('#preferences').textContent.includes('Per dish ₹300') && document.querySelector('#count').textContent === '0'");
    await js("document.querySelector('#budgets [name=clear]').checked=true; document.querySelector('#budgets').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('₹300 → None')");
    await click('#proposal button.primary');
    await check("!document.querySelector('#preferences').textContent.includes('Per dish')");
    await js("document.querySelector('#budgets').closest('details').open=true; document.querySelector('#budgets [name=item]').value='300'; document.querySelector('#budgets [name=clear]').focus()");
    await send('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
    await send('Input.dispatchKeyEvent',{type:'keyUp',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
    assert(await js("document.activeElement.matches('#budgets [type=submit]:focus-visible')"));
    await js("document.querySelector('#budgets').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Per-dish budget: None → ₹300')");
    assert(await js("!document.querySelector('#preferences').textContent.includes('Per dish')"));
    await click('#proposal button.primary');
    await check("document.querySelector('#preferences').textContent.includes('Per dish ₹300')");
    assert(await js('document.documentElement.scrollWidth <= innerWidth'));
    await screenshot(name+'-budget-controls');
    await js("document.querySelector('#budgets [name=clear]').checked=true; document.querySelector('#budgets').requestSubmit()");
    await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('₹300 → None')");
    await click('#proposal button.primary');
    await check("!document.querySelector('#preferences').textContent.includes('Per dish') && document.querySelector('#status').textContent.includes('Budgets updated')");
    if (name === 'mobile') {
      await js("document.querySelector('#message').value='find sample spice kitchen'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#recommendations').textContent.includes('Review possible limit changes')");
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent.includes('Review possible')).click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('matched the restaurant name')");
      assert(await js("!document.querySelector('#proposal').textContent.includes('matched the dish name')"));
      await click('#proposal button.secondary');
      await check("document.querySelector('#proposal').hidden");
      await js("document.querySelector('#message').value='find paneer'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#recommendations').textContent.includes('Review possible limit changes')");
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent.includes('Review possible')).click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Paneer rice bowl')");
      assert(await js("document.querySelector('#proposal').textContent.includes('₹150') && document.querySelector('#proposal').textContent.includes('₹249')"));
      assert(await js("!document.querySelector('#proposal').textContent.includes('Jain dal rice')"));
      await screenshot('mobile-alternative-review');
      await click('#proposal button.secondary');
      await check("document.querySelector('#proposal').hidden");
      assert(await js("document.querySelector('#count').textContent === '0'"));
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent.includes('Review possible')).click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal button.primary')");
      await js("window.__staleProposal = document.querySelector('#proposal button.primary'); document.querySelector('#message').value='yes'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#proposal').hidden && document.querySelector('#messages').textContent.includes('chat message cannot place')");
      await js("window.__staleProposal.click()");
      await check("document.querySelector('#status').textContent.includes('No matching current review')");
      assert(await js("document.querySelector('#count').textContent === '0'"));
      await js("document.querySelector('#message').value='find paneer'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#recommendations').textContent.includes('Review possible')");
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent.includes('Review possible')).click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal button.primary')");
      await click('#proposal button.primary');
      await check("document.querySelector('#preferences').textContent.includes('₹249')");
      assert(await js("document.querySelector('#count').textContent === '0' && document.querySelector('#order').hidden"));
      await js("document.querySelector('#message').value='find two paneer'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#recommendations').textContent.includes('Review possible')");
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent.includes('Review possible')).click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('₹498')");
      assert(await js("document.querySelector('#proposal').textContent.includes('2 additional portions')"));
      await screenshot('mobile-two-portion-review');
      await click('#proposal button.secondary');
      await check("document.querySelector('#proposal').hidden");
      assert(await js("document.querySelector('#count').textContent === '0' && document.querySelector('#preferences').textContent.includes('₹249')"));
      await js(`fetch('/api/genie/session', {method:'POST', headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},
        body:JSON.stringify({city:'Pune', diet:'veg', allergens:[], budget:5000})}).then(response => {
          if (!response.ok) throw Error('Could not start second fixture session');
          location.reload();
        })`);
      await check("document.readyState==='complete' && !document.querySelector('#chat-panel').hidden");
    }
    await js("document.querySelector('#message').value='show food'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false'");
    await check("document.querySelectorAll('#recommendations .card button').length>0");
    interruptedCart = false;
    await send('Fetch.enable',{patterns:[{urlPattern:'*/api/genie/cart',requestStage:'Request'}]});
    await js("[...document.querySelectorAll('#recommendations .card button')].find(button => button.closest('.card').textContent.includes('Jain dal rice')).click()");
    await check("!document.querySelector('#cart-recovery').hidden");
    assert(interruptedCart);
    await send('Fetch.disable');
    if (name === 'mobile') {
      await send('Network.clearBrowserCookies');
      await send('Page.navigate',{url:base+'/'});
      await check("document.querySelector('#status').textContent.includes('previous cart edit is unconfirmed') && document.querySelector('#status').textContent.includes('lost temporary session cannot be recovered')");
      await js("document.querySelector('#entry [name=budget]').value=5000");
      await click('#entry button[type=submit]');
      await check("!document.querySelector('#chat-panel').hidden");
      assert(await js("document.querySelector('#status').textContent.includes('another session remains unconfirmed')"));
      await js("document.querySelector('#message').value='show food'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false' && document.querySelectorAll('#recommendations .card button').length > 0");
    } else {
      await click('#cart-recovery button');
      await check("document.querySelector('#cart-recovery').hidden && document.querySelector('#count').textContent === '0'");
      assert(await js("document.querySelector('#status').textContent.includes('individual outcome is unknown')"));
    }
    interruptedCart = false;
    await send('Fetch.enable',{patterns:[{urlPattern:'*/api/genie/cart',requestStage:'Response'}]});
    await js("[...document.querySelectorAll('#recommendations .card button')].find(button => button.closest('.card').textContent.includes('Jain dal rice')).click()");
    await check("!document.querySelector('#cart-recovery').hidden && document.querySelector('#cart-recovery').textContent.includes('outcome unknown')");
    assert(interruptedCart);
    assert(await js("document.querySelector('#review').disabled && document.querySelector('#composer').inert"));
    await send('Fetch.disable');
    await screenshot(name+'-cart-outcome-unknown');
    if (name === 'desktop' && process.env.TWIGGY_CART_RESTART_PID) {
      const python = process.env.TWIGGY_BROWSER_PYTHON;
      assert(python && process.env.TWIGGY_DEV_DB, 'Cart restart needs an isolated database and Python executable');
      process.kill(Number(process.env.TWIGGY_CART_RESTART_PID), 'SIGTERM');
      await until(async () => { try { await fetch(base + '/health'); return false; } catch { return true; } });
      restartedServer = spawn(python, ['-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',new URL(base).port,'--no-access-log'],
        {env:process.env, stdio:'ignore'});
      await until(async () => { try { return (await fetch(base + '/health')).ok; } catch { return false; } });
      await send('Page.navigate',{url:base+'/'});
      await check("document.readyState==='complete' && !!document.querySelector('#credentials')");
      await js(`document.querySelector('#credentials [name=username]').value=${JSON.stringify(username)};
        document.querySelector('#credentials [name=password]').value=${JSON.stringify(password)}`);
      await click('#credentials button[type=submit]');
      await check("!document.querySelector('#chat-panel').hidden && !document.querySelector('#cart-recovery').hidden");
      await screenshot('desktop-cart-recovery-after-restart');
    }
    await send('Page.navigate',{url:base+'/'});
    await check("document.readyState==='complete' && !document.querySelector('#cart-recovery').hidden && document.querySelector('#composer').inert");
    await click('#cart-recovery button');
    await check("document.querySelector('#cart-recovery').hidden && document.querySelector('#count').textContent === '1'");
    assert(await js("document.querySelector('#status').textContent.includes('individual outcome is unknown')"));
    interruptedCart = false;
    await send('Fetch.enable',{patterns:[{urlPattern:'*/api/genie/cart',requestStage:'Response'}]});
    await js("document.querySelector('.qty button:last-child').click()");
    await check("!document.querySelector('#cart-recovery').hidden");
    assert(interruptedCart);
    await send('Fetch.disable');
    await click('#cart-recovery button');
    await check("document.querySelector('#cart-recovery').hidden && document.querySelector('#count').textContent === '2'");
    await js("document.querySelector('.qty button:first-child').click()");
    await check("document.querySelector('#count').textContent === '1'");
    await js("document.querySelector('.qty button:first-child').click()");
    await check("document.querySelector('#count').textContent === '0'");
    await js("document.querySelector('#message').value='show food'; document.querySelector('#composer').requestSubmit()");
    await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false' && document.querySelectorAll('#recommendations .card button').length > 0");
    if (name === 'desktop') {
      assert(await js("!document.querySelector('#recommendations').textContent.includes('Groundnut curry')"));
    }
    if (name === 'desktop') {
      await js("document.querySelector('#recommendations details:last-child').open = true");
      await js("document.querySelectorAll('#recommendations select').forEach(select => { select.value = 'd4'; })");
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent === 'Review selected basket').click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('₹400')");
      assert(await js("document.querySelector('#count').textContent === '0'"));
      await screenshot('desktop-basket-review');
      await click('#proposal button.primary');
      await check("document.querySelector('#count').textContent === '2'");
      await js("document.querySelectorAll('#recommendations select')[0].value = 'd1'");
      await js("[...document.querySelectorAll('#recommendations button')].find(button => button.textContent.includes('Review repair')).click()");
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Paneer rice bowl')");
      assert(await js("document.querySelector('#proposal').textContent.includes('2 × Jain dal rice') && document.querySelector('#proposal').textContent.includes('Total change: +₹49') && document.querySelector('#count').textContent === '2'"));
      await screenshot('desktop-repair-review');
      await click('#proposal button.primary');
      await check("document.querySelector('#cart').textContent.includes('Paneer rice bowl')");
      if (process.env.TWIGGY_BROWSER_DISRUPTION === '1') {
        const python = process.env.TWIGGY_BROWSER_PYTHON, db = process.env.TWIGGY_DEV_DB;
        assert(python && db, 'Disruption test requires its isolated synthetic database');
        const setAvailability = value => {
          const changed = spawnSync(python, ['-c',
            'import json,sqlite3,sys; c=sqlite3.connect(sys.argv[1]); r=json.loads(c.execute("SELECT restaurants FROM development_catalog WHERE id=1").fetchone()[0]); next(d for x in r for d in x["dishes"] if d["id"]=="d1")["available"]=sys.argv[2]=="true"; c.execute("UPDATE development_catalog SET restaurants=? WHERE id=1",(json.dumps(r),)); c.commit()',
            db, String(value)]);
          assert.equal(changed.status, 0, 'Synthetic catalog update failed');
        };
        try {
          setAvailability(false);
          await send('Page.navigate',{url:base+'/'});
          await check("!document.querySelector('#chat-panel').hidden && document.querySelector('#cart').textContent.includes('unavailable')");
          assert(await js("document.querySelector('#review').disabled && !document.querySelector('#repair-cart').hidden"));
          await click('#repair-cart');
          await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Proposed cart:')");
          assert(await js("document.querySelector('#proposal').textContent.includes('2 × Jain dal rice') && document.querySelector('#proposal').textContent.includes('names share the word rice (literal only)') && document.querySelector('#proposal').textContent.includes('does not establish ingredients or spice') && document.querySelector('#proposal').textContent.includes('exclusions: peanut') && document.querySelector('#count').textContent === '2'"));
          await screenshot('desktop-disruption-repair');
          await click('#proposal button.primary');
          await check("document.querySelector('#cart').textContent.includes('Jain dal rice') && !document.querySelector('#cart').textContent.includes('Paneer rice bowl')");
        } finally { setAvailability(true); }
        const setDalPrice = price => {
          const changed = spawnSync(python, ['-c',
            'import json,sqlite3,sys; c=sqlite3.connect(sys.argv[1]); r=json.loads(c.execute("SELECT restaurants FROM development_catalog WHERE id=1").fetchone()[0]); next(d for x in r for d in x["dishes"] if d["id"]=="d4")["price_paise"]=int(sys.argv[2]); c.execute("UPDATE development_catalog SET restaurants=? WHERE id=1",(json.dumps(r),)); c.commit()',
            db, String(price)]);
          assert.equal(changed.status, 0, 'Synthetic price update failed');
        };
        try {
          setDalPrice(26000);
          await send('Page.navigate',{url:base+'/'});
          await check("!document.querySelector('#chat-panel').hidden && document.querySelector('#cart').textContent.includes('Current listed item subtotal: ₹520')");
          assert(await js("document.querySelector('#review').disabled && document.querySelector('#cart').textContent.includes('not a checkout quote')"));
          await click('#repair-cart');
          await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Proposed item total compared with current listings')");
          assert(await js("document.querySelector('#proposal').textContent.includes('₹520') && document.querySelector('#proposal').textContent.includes('−₹22') && document.querySelector('#proposal').textContent.includes('earlier price is not known') && document.querySelector('#proposal').textContent.includes('cart needs attention: Cart total exceeds the applicable budget') && document.querySelector('#count').textContent === '2'"));
          await screenshot('desktop-price-repair-review');
          await click('#proposal button.primary');
          await check("document.querySelector('#cart').textContent.includes('Paneer rice bowl') && !document.querySelector('#cart').textContent.includes('Jain dal rice')");
        } finally { setDalPrice(20000); }
        await js("document.querySelector('#message').value='show food'; document.querySelector('#composer').requestSubmit()");
        await check("document.querySelector('#composer').getAttribute('aria-busy') === 'false' && document.querySelector('#recommendations').textContent.includes('Paneer rice bowl')");
      }
      for (const count of ['1', '0']) {
        await js("document.querySelector('.qty button:first-child').click()");
        await check("document.querySelector('#count').textContent === " + JSON.stringify(count));
      }
    }
    const initialDish = name === 'desktop' ? 'Paneer rice bowl' : 'Jain dal rice';
    await js(`[...document.querySelectorAll('#recommendations .card button')].find(b=>b.closest('.card').textContent.includes(${JSON.stringify(initialDish)})).click()`);
    await check("document.querySelector('#count').textContent==='1'");
    if (name === 'mobile') {
      await click('#repair-cart');
      await check("!document.querySelector('#proposal').hidden && document.querySelector('#proposal').textContent.includes('Proposed cart:')");
      assert(await js("document.querySelector('#count').textContent === '1' && document.querySelector('#proposal').textContent.includes('No replacement is needed') && !document.querySelector('#proposal button.primary') && document.documentElement.scrollWidth <= innerWidth"));
      await screenshot('mobile-cart-repair-review');
      await click('#proposal button.secondary');
      await check("document.querySelector('#proposal').hidden && document.querySelector('#count').textContent === '1'");
    }
    if (name === 'desktop') {
      await js("document.querySelector('#message').value='Replace the paneer with Jain dal rice'; document.querySelector('#composer').requestSubmit()");
      await check("document.querySelector('#cart').textContent.includes('Jain dal rice')");
      await check("!document.querySelector('#review').disabled");
      await click('#review');
      await check("!document.querySelector('#preview').hidden");
      await click('#preview .secondary');
      await check("document.querySelector('#preview').hidden && document.querySelector('#status').textContent.includes('Preview declined')");
    }
    const count = name === 'mobile' ? 11 : 2;
    for (let n=2;n<=count;n++) {
      await js("document.querySelector('.qty button:last-child').focus(); document.activeElement.click()");
      await check("document.querySelector('#count').textContent==="+JSON.stringify(String(n)));
      assert(await js("document.activeElement.matches('.qty button:last-child')"));
    }
    await click('#review');
    await check("!document.querySelector('#preview').hidden");
    assert(await js("document.querySelector('#preview').textContent.includes('₹"+count*200+"')"));
    assert(await js('document.documentElement.scrollWidth <= innerWidth'));
    await screenshot(name+'-preview');
    await approveWithKeyboard();
    if (name === 'mobile') {
      await check("document.querySelector('#preview').textContent.includes('One more confirmation')");
      assert(await js("document.querySelector('#order').hidden"));
      await screenshot('mobile-second-approval');
      await send('Fetch.enable',{patterns:[{urlPattern:'*/api/genie/approve',requestStage:'Response'}]});
      await approveWithKeyboard();
      await check("document.querySelector('#order').textContent.includes('Check your order status')");
      assert(interruptedApproval);
      await send('Fetch.disable');
      await screenshot('mobile-unknown-outcome');
      await click('#order button');
    }
    await check("document.querySelector('#order').textContent.includes('PLACED')");
    await check("document.querySelector('#order ol[aria-label=\"Simulated order timeline\"] li') !== null");
    if (name === 'desktop' && process.env.TWIGGY_BROWSER_RESTART_PID) {
      const python = process.env.TWIGGY_BROWSER_PYTHON;
      const db = process.env.TWIGGY_DEV_DB;
      assert(python && db, 'Restart test requires its isolated database and Python executable');
      const orderId = await js("fetch('/api/genie/orders').then(response => response.json()).then(data => data.orders[0].order_id)");
      assert(orderId, 'Expected the account-owned synthetic order');
      const advance = seconds => {
        const result = spawnSync(python, ['-c',
          'import sqlite3,sys,time; c=sqlite3.connect(sys.argv[1]); c.execute("UPDATE orders SET placed_at=? WHERE id=?", (time.time()-int(sys.argv[2]), sys.argv[3])); c.commit()',
          db, String(seconds), orderId]);
        assert.equal(result.status, 0, 'Controlled test clock update failed');
      };
      advance(65);
      await check("document.querySelector('#order').textContent.includes('ACCEPTED')");
      await screenshot('desktop-tracking-transition');
      process.kill(Number(process.env.TWIGGY_BROWSER_RESTART_PID), 'SIGTERM');
      await until(async () => {
        try { await fetch(base + '/health'); return false; } catch { return true; }
      });
      restartedServer = spawn(python, ['-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',new URL(base).port,'--no-access-log'],
        {env:process.env, stdio:'ignore'});
      await until(async () => {
        try { return (await fetch(base + '/health')).ok; } catch { return false; }
      });
      await send('Page.navigate',{url:base+'/'});
      await check("document.readyState==='complete' && !!document.querySelector('#credentials')");
      await js(`document.querySelector('#credentials [name=username]').value=${JSON.stringify(username)};
        document.querySelector('#credentials [name=password]').value=${JSON.stringify(password)}`);
      await click('#credentials button[type=submit]');
      await check("!document.querySelector('#chat-panel').hidden && !document.querySelector('#history').hidden");
      await click('#history');
      await check("document.querySelector('#recent-orders button') !== null");
      await click('#recent-orders button');
      await check("document.querySelector('#order').textContent.includes('ACCEPTED') && document.querySelector('#order ol li') !== null");
      advance(250);
      await check("document.querySelector('#order').textContent.includes('DELIVERED')");
      await screenshot('desktop-tracking-after-restart');
      assert(await js("document.querySelector('#order button:last-child').disabled"));
      console.log('desktop SSE transition and restart passed');
      continue;
    }
    if (name === 'desktop') {
      await js(`window.__trackCalls = 0;
        window.__originalFetch = window.fetch;
        window.fetch = function(...args) {
          if (String(args[0]).includes('/api/genie/order/track')) window.__trackCalls++;
          return window.__originalFetch.apply(this, args);
        };`);
      await until(() => js('window.__trackCalls > 0'));
      assert(await js("document.querySelector('#order').textContent.includes('PLACED')"));
    }
    await click('#order button:first-child');
    await check("document.querySelector('#status').textContent.includes('Simulated status')");
    await click('#order button:last-child');
    await check("document.querySelector('#order').textContent.includes('CANCELLED')");
    console.log(name+' authenticated demo flow passed');
  }
} finally {
  ws?.close();
  chrome.kill();
  restartedServer?.kill();
  await delay(300);
  await rm(profile,{recursive:true,force:true,maxRetries:2});
}
