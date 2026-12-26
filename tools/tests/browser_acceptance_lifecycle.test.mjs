import test from 'node:test';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {mkdtemp,readFile,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {observeExit,cleanupBrowser,finishAcceptance} from '../browser_acceptance_lifecycle.mjs';

test('waits for the owned child to exit before removing its profile',async()=>{
  const profile=await mkdtemp(join(tmpdir(),'twiggy-flagship-browser-'));
  const child=spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:'ignore'});
  const exited=observeExit(child);
  let removed=false;
  await cleanupBrowser({child,exited,profile,remove:async(path,options)=>{
    assert(child.exitCode!==null || child.signalCode!==null);removed=true;await rm(path,options);
  }});
  assert(removed);
});

test('retries transient cleanup errors and rejects unexpected profile paths',async()=>{
  let calls=0; const child={exitCode:0,signalCode:null};
  await cleanupBrowser({child,exited:Promise.resolve({code:0}),profile:join(tmpdir(),'twiggy-flagship-browser-fake'),
    pause:async()=>{},remove:async()=>{calls++;if(calls<3)throw Object.assign(new Error('busy'),{code:'ENOTEMPTY'})}});
  assert.equal(calls,3);
  await assert.rejects(cleanupBrowser({child,exited:Promise.resolve({code:0}),profile:join(tmpdir(),'unrelated-profile'),remove:async()=>{throw Error('must not remove')}}),{code:'INVALID_PROFILE'});
});

test('persists functional pass separately when cleanup fails',async()=>{
  const dir=await mkdtemp(join(tmpdir(),'twiggy-lifecycle-test-'));
  try {
    const results={functional_status:'PASS',viewports:[{name:'desktop'},{name:'mobile'}]};
    await assert.rejects(finishAcceptance({results,cleanup:async()=>{throw Object.assign(new Error('busy'),{code:'ENOTEMPTY'})},
      write:r=>writeFile(join(dir,'result.json'),JSON.stringify(r),{flag:'wx',mode:0o600})}),{code:'ENOTEMPTY'});
    const saved=JSON.parse(await readFile(join(dir,'result.json'),'utf8'));
    assert.equal(saved.functional_status,'PASS');assert.equal(saved.cleanup_status,'FAIL');assert.equal(saved.status,'FAIL');
    assert.equal(saved.cleanup_error_code,'ENOTEMPTY');
  } finally {await rm(dir,{recursive:true,force:true})}
});

test('keeps the original functional error and writes partial results',async()=>{
  const original=new Error('original functional failure');let saved;
  const oldError=console.error;console.error=()=>{};
  try {
    await assert.rejects(finishAcceptance({results:{functional_status:'FAIL'},functionalError:original,
      cleanup:async()=>{throw Object.assign(new Error('cleanup'),{code:'EBUSY'})},write:async r=>{saved=structuredClone(r)}}),e=>e===original);
    assert.equal(saved.functional_status,'FAIL');assert.equal(saved.cleanup_status,'FAIL');assert.equal(saved.status,'FAIL');
  } finally {console.error=oldError}
});

test('does not overwrite existing evidence',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'twiggy-lifecycle-test-'));const file=join(dir,'result.json');
 try {await writeFile(file,'original');await assert.rejects(finishAcceptance({results:{functional_status:'PASS'},cleanup:async()=>{},write:r=>writeFile(file,JSON.stringify(r),{flag:'wx'})}),{code:'EEXIST'});assert.equal(await readFile(file,'utf8'),'original')}
 finally {await rm(dir,{recursive:true,force:true})}
});

test('incomplete functional checks cannot produce a successful run',async()=>{
 let saved;
 await assert.rejects(finishAcceptance({results:{functional_status:'INCOMPLETE'},cleanup:async()=>{},write:async r=>{saved=structuredClone(r)}}),/not completed/);
 assert.equal(saved.status,'FAIL');assert.equal(saved.cleanup_status,'PASS');
});

test('retains the profile if the owned browser does not terminate',async()=>{
 const signals=[];let removed=false;
 const child={exitCode:null,signalCode:null,kill:signal=>signals.push(signal)};
 await assert.rejects(cleanupBrowser({child,exited:new Promise(()=>{}),profile:join(tmpdir(),'twiggy-flagship-browser-fake'),
   terminateMs:1,killMs:1,remove:async()=>{removed=true}}),{code:'BROWSER_STILL_RUNNING'});
 assert.deepEqual(signals,['SIGTERM','SIGKILL']);assert.equal(removed,false);
});

test('limits cleanup retries and reports persistent failure',async()=>{
 let attempts=0;
 await assert.rejects(cleanupBrowser({child:{exitCode:0,signalCode:null},exited:Promise.resolve({code:0}),
   profile:join(tmpdir(),'twiggy-flagship-browser-fake'),attempts:3,pause:async()=>{},
   remove:async()=>{attempts++;throw Object.assign(new Error('busy'),{code:'EBUSY'})}}),{code:'EBUSY'});
 assert.equal(attempts,3);
});
