// Lifecycle helpers for the synthetic browser runner. Only its own child and
// its own mkdtemp profile are eligible for termination and removal.
import {rm, realpath} from 'node:fs/promises';
import {basename, dirname, resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {setTimeout as delay} from 'node:timers/promises';

export function observeExit(child) {
  return new Promise(resolveExit => {
    child.once('error', error => resolveExit({error}));
    child.once('exit', (code, signal) => resolveExit({code, signal}));
  });
}

async function waitBounded(promise, milliseconds) {
  let timer;
  try {
    return await Promise.race([promise, new Promise(resolveTimeout => {
      timer=setTimeout(() => resolveTimeout(null), milliseconds);
    })]);
  } finally { clearTimeout(timer); }
}

export async function cleanupBrowser({child, exited, profile, remove=rm, pause=delay,
                                       terminateMs=5000, killMs=3000, attempts=5}) {
  // No process group or system-wide process discovery: signals target only the
  // ChildProcess this runner spawned. Do not remove a profile while it runs.
  if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM');
  let outcome=await waitBounded(exited,terminateMs);
  if (!outcome) {
    if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
    outcome=await waitBounded(exited,killMs);
  }
  if (!outcome) throw Object.assign(new Error('Browser did not terminate; profile retained.'),{code:'BROWSER_STILL_RUNNING'});
  if (outcome.error) throw Object.assign(new Error('Browser process could not be started or observed; profile retained.'),{code:'BROWSER_PROCESS_ERROR',cause:outcome.error});
  const path=resolve(profile), tmp=await realpath(tmpdir());
  if (dirname(path)!==tmp || !basename(path).startsWith('twiggy-flagship-browser-'))
    throw Object.assign(new Error('Refusing to remove an unexpected browser profile path.'),{code:'INVALID_PROFILE'});
  for (let attempt=0;attempt<attempts;attempt++) {
    try { await remove(path,{recursive:true,force:true}); return; }
    catch (error) {
      if (!['ENOTEMPTY','EBUSY','EPERM'].includes(error.code) || attempt===attempts-1) throw error;
      await pause(100*(attempt+1));
    }
  }
}

// Preserve the original functional exception even when cleanup or writing
// evidence also fails. Cleanup diagnostics are persisted without raw messages.
export async function finishAcceptance({results, functionalError, cleanup, write}) {
  let cleanupError, writeError;
  try { await cleanup(); } catch (error) { cleanupError=error; }
  results.cleanup_status=cleanupError?'FAIL':'PASS';
  if (cleanupError) results.cleanup_error_code=cleanupError.code || 'UNKNOWN';
  results.status=results.functional_status==='PASS' && !cleanupError ? 'PASS' : 'FAIL';
  try { await write(results); } catch(error) { writeError=error; }
  if (functionalError) {
    if (cleanupError) console.error('Browser cleanup failed:',cleanupError.code || 'UNKNOWN');
    if (writeError) console.error('Browser result persistence failed:',writeError.code || 'UNKNOWN');
    throw functionalError;
  }
  if (writeError) throw writeError;
  if (cleanupError) throw cleanupError;
  if (results.functional_status!=='PASS') throw new Error('Functional browser acceptance was not completed.');
}
