const test=require('node:test');
const assert=require('node:assert/strict');
const create=require('../../frontend/chat-cancel.js');

test('registered workflow sends one owner-scoped stop before ending presentation',async()=>{
 const events=[];let finish;
 const gate=new Promise(resolve=>{finish=resolve});
 const c=create(async id=>{events.push(['server',id]);await gate;return {status:'CANCELLATION_REQUESTED'}},()=>events.push(['presentation']));
 c.register({cancellation_available:true,workflow_id:'synthetic_workflow_123456'});
 const first=c.stop(),second=c.stop();assert.equal(first,second);
 assert.deepEqual(events,[['server','synthetic_workflow_123456']]);finish();
 assert.equal(await first,'REQUESTED');assert.deepEqual(events.map(x=>x[0]),['server','presentation']);
});
test('missing target stops display without claiming server cancellation',async()=>{
 let attempts=0,aborts=0;const c=create(async()=>{attempts++},()=>aborts++);
 c.register({cancellation_available:true,workflow_id:'bad'});
 assert.equal(await c.stop(),'PRESENTATION_ONLY');assert.equal(attempts,0);assert.equal(aborts,1);
});
test('unavailable stop does not claim cancellation; completed stream cannot be stopped',async()=>{
 let aborted=0;const c=create(async()=>{throw Error('offline')},()=>aborted++);
 c.register({cancellation_available:true,workflow_id:'synthetic_workflow_123456'});
 assert.equal(await c.stop(),'UNCONFIRMED');assert.equal(aborted,1);
 const done=create(async()=>{throw Error('unexpected')},()=>{throw Error('unexpected')});done.close();
 assert.equal(await done.stop(),'ALREADY_FINISHED');
});
