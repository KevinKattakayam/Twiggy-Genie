const {test} = require('node:test');
const assert = require('node:assert/strict');
const selection = require('../frontend/group-selection.js');
const invitation = require('../frontend/group-invitation.js');

test('adding a discovered dish preserves all existing quantities and locks', () => {
  const original=[{dish_id:'sample-a',quantity:2,locked:true},{dish_id:'sample-b',quantity:1,locked:false}];
  const result=selection.add(original,'sample-c');
  assert.deepEqual(result,[...original,{dish_id:'sample-c',quantity:1,locked:false}]);
  result[0].quantity=1;
  assert.equal(original[0].quantity,2);
  assert.equal(selection.add(original,'sample-a'),null);
});
test('protected selections need an explicit separate unlock before editing', () => {
  const original=[{dish_id:'sample-a',quantity:2,locked:true}];
  assert.throws(()=>selection.change(original,'sample-a','remove'),/Unlock/);
  assert.throws(()=>selection.change(original,'sample-a','increase'),/Unlock/);
  const unlocked=selection.change(original,'sample-a','lock');
  assert.deepEqual(unlocked,[{dish_id:'sample-a',quantity:2,locked:false}]);
  assert.deepEqual(selection.change(unlocked,'sample-a','decrease'),[{dish_id:'sample-a',quantity:1,locked:false}]);
  assert.equal(original[0].locked,true);
});
test('malformed and duplicate selections fail closed', () => {
  assert.throws(()=>selection.add([{dish_id:'a',quantity:1,locked:false},{dish_id:'a',quantity:1,locked:true}],'b'));
  assert.throws(()=>selection.add([{dish_id:'a',quantity:0,locked:false}],'b'));
  assert.throws(()=>selection.change([], 'a', 'remove'));
});
test('one-use invitation survives sign-in reload in the same tab and is cleared after joining', () => {
  const token=['synthetic','invitation','1234567890'].join('_');
  const location={hash:'#group-invite='+token,pathname:'/',search:'?screen=group'};
  const storage=new Map();
  const tab={setItem:(key,value)=>storage.set(key,value),getItem:key=>storage.get(key)||null,removeItem:key=>storage.delete(key)};
  const history={replaceState:(_state,_title,url)=>{assert.equal(url,'/?screen=group');location.hash='';}};
  assert.equal(invitation.capture(location,history,tab),token);
  assert.equal(location.hash,'');
  assert.equal(invitation.capture(location,history,tab),token);
  invitation.clear(location,history,tab);
  assert.equal(invitation.capture(location,history,tab),null);
});
test('blocked session storage keeps the fragment for sign-in and no token is invented', () => {
  const token=['synthetic','invitation','1234567890'].join('_');
  const location={hash:'#group-invite='+token,pathname:'/',search:''};
  const blocked={setItem(){throw Error('disabled');},getItem(){throw Error('disabled');},removeItem(){throw Error('disabled');}};
  let replacements=0;const history={replaceState(){replacements++;}};
  assert.equal(invitation.capture(location,history,blocked),token);
  assert.equal(replacements,0);
  assert.equal(invitation.capture({hash:'#group-invite=bad',pathname:'/',search:''},history,blocked),null);
  invitation.clear(location,history,blocked);
  assert.equal(replacements,1);
});
test('a malformed incoming invitation does not restore an unrelated pending invitation', () => {
  const prior=['synthetic','old_invitation','1234567890'].join('_');
  const values=new Map([['twiggy-pending-group-invitation',prior]]);
  const storage={setItem:(key,value)=>values.set(key,value),getItem:key=>values.get(key)||null,removeItem:key=>values.delete(key)};
  const location={hash:'#group-invite=invalid',pathname:'/',search:''};
  const history={replaceState(){location.hash='';}};
  assert.equal(invitation.capture(location,history,storage),null);
  assert.equal(invitation.capture(location,history,storage),null);
  assert.equal(values.size,0);
});
const locationHelper = require('../frontend/context-location.js');
test('device location is rounded and obtained only by invoking the helper', async () => {
  let calls=0;
  const device={getCurrentPosition(ok,_fail,options){calls++;assert.equal(options.enableHighAccuracy,false);ok({coords:{latitude:18.52371,longitude:73.85612}});}};
  assert.equal(calls,0);
  assert.deepEqual(await locationHelper.approximate(device),{latitude:18.52,longitude:73.86});
  assert.equal(calls,1);
});
test('device denial and malformed coordinates fail without provider calls', async () => {
  await assert.rejects(locationHelper.approximate({getCurrentPosition(_ok,fail){fail({code:1});}}),/Location unavailable/);
  await assert.rejects(locationHelper.approximate({getCurrentPosition(ok){ok({coords:{latitude:91,longitude:20}});}}),/Location unavailable/);
  await assert.rejects(locationHelper.approximate(undefined),/Location unavailable/);
});
