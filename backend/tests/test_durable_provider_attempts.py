import asyncio
import multiprocessing
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from backend import durable_provider_attempts as journal
from backend import provider_orchestration as orchestration
from backend import workflow_context


def _reserve(path, barrier, output):
    barrier.wait()
    try:
        journal.reserve(path,'workflow',1,'session',None,'groq','model',10,10)
        output.put('reserved')
    except journal.AdmissionError:
        output.put('rejected')


def _reserve_and_wait(path, output):
    attempt=journal.reserve(path,'workflow',1,'session',None,'groq','model',10,10)
    output.put(attempt)
    time.sleep(30)


class DurableProviderAttemptTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=str(Path(self.tmp.name)/'commerce.sqlite')
        sqlite3.connect(self.path).close()
        journal.create(self.path,'workflow',1,'session',None,time.time()+60,1,40)

    def tearDown(self):self.tmp.cleanup()

    def test_competing_processes_share_atomic_attempt_limit(self):
        ctx=multiprocessing.get_context('spawn')
        barrier=ctx.Barrier(2); output=ctx.Queue()
        workers=[ctx.Process(target=_reserve,args=(self.path,barrier,output)) for _ in range(2)]
        for p in workers:p.start()
        for p in workers:p.join(15)
        try:
            self.assertTrue(all(p.exitcode==0 for p in workers))
            self.assertEqual(sorted([output.get(timeout=3),output.get(timeout=3)]),['rejected','reserved'])
            with sqlite3.connect(self.path) as db:self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1').fetchone()[0],1)
        finally:
            for p in workers:
                if p.is_alive():p.terminate();p.join(3)

    def test_killed_after_reservation_remains_unknown_and_scoped(self):
        ctx=multiprocessing.get_context('spawn'); output=ctx.Queue()
        process=ctx.Process(target=_reserve_and_wait,args=(self.path,output));process.start()
        try:
            attempt=output.get(timeout=10)
            process.terminate();process.join(5)
            self.assertIsNotNone(process.exitcode)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT state FROM provider_attempts_v1 WHERE attempt_id=?',(attempt,)).fetchone()[0],'DISPATCH_POSSIBLE')
                self.assertNotIn('session',str(db.execute('SELECT * FROM provider_workflows_v1').fetchone()))
            with self.assertRaises(journal.AdmissionError):journal.reserve(self.path,'workflow',1,'session',None,'groq','model',1,1)
            with self.assertRaises(journal.AdmissionError):journal.transition(self.path,'workflow',2,'session',None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
            with self.assertRaises(journal.AdmissionError):journal.transition(self.path,'workflow',1,'other',None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        finally:
            if process.is_alive():process.terminate();process.join(3)

    def test_reported_usage_transitions_are_compare_and_set(self):
        attempt=journal.reserve(self.path,'workflow',1,'session',None,'groq','model',10,10)
        journal.transition(self.path,'workflow',1,'session',None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        journal.transition(self.path,'workflow',1,'session',None,attempt,'RESPONSE_RECEIVED','REPORTED',(4,3))
        with self.assertRaises(journal.AdmissionError):journal.transition(self.path,'workflow',1,'session',None,attempt,'RESPONSE_RECEIVED','REPORTED',(4,3))
        journal.finish(self.path,'workflow',1,'session',None)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT state FROM provider_workflows_v1').fetchone()[0],'FINISHED')
            self.assertEqual(db.execute('SELECT reported_input,reported_output FROM provider_attempts_v1').fetchone(),(4,3))

    def test_unknown_usage_blocks_further_reservation_with_token_limit(self):
        with sqlite3.connect(self.path) as db:db.execute('UPDATE provider_workflows_v1 SET attempt_limit=2')
        attempt=journal.reserve(self.path,'workflow',1,'session',None,'groq','model',10,10)
        journal.transition(self.path,'workflow',1,'session',None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        journal.transition(self.path,'workflow',1,'session',None,attempt,'RESPONSE_RECEIVED','USAGE_UNKNOWN')
        with self.assertRaises(journal.AdmissionError):journal.reserve(self.path,'workflow',1,'session',None,'groq','model',1,1)
        journal.finish(self.path,'workflow',1,'session',None)
        with sqlite3.connect(self.path) as db:self.assertEqual(db.execute('SELECT state FROM provider_workflows_v1').fetchone()[0],'INTERRUPTED')

    def test_reported_usage_is_counted_before_next_reservation(self):
        with sqlite3.connect(self.path) as db:db.execute('UPDATE provider_workflows_v1 SET attempt_limit=3')
        attempt=journal.reserve(self.path,'workflow',1,'session',None,'groq','model',10,10)
        journal.transition(self.path,'workflow',1,'session',None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        journal.transition(self.path,'workflow',1,'session',None,attempt,'RESPONSE_RECEIVED','REPORTED',(20,10))
        with self.assertRaises(journal.AdmissionError):journal.reserve(self.path,'workflow',1,'session',None,'groq','model',6,5)
        journal.reserve(self.path,'workflow',1,'session',None,'groq','model',5,5)


class IntegratedProviderAttemptTest(unittest.IsolatedAsyncioTestCase):
    async def test_provider_dispatch_is_journaled_before_and_after_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'db');sqlite3.connect(path).close()
            execution=workflow_context.Workflow.start(1,estimated_token_limit=500,reserved_output_tokens=10)
            execution.journal_path=path;execution.journal_session='session'
            execution.admit_provider_request({'message':'private text'},1024)
            async def provider():
                with sqlite3.connect(path) as db:
                    self.assertEqual(db.execute('SELECT state FROM provider_attempts_v1').fetchone()[0],'DISPATCH_POSSIBLE')
                return {'answer':'private model output'}
            marker=workflow_context.CURRENT.set(execution)
            try:
                await orchestration.choose([orchestration.Adapter('groq','model',frozenset({'tools'}),provider)],frozenset({'tools'}),orchestration.ExecutionState.PRE_MUTATION,execution.provider_budget)
                execution.record_usage({'in':5,'out':6},'in','out')
                execution.finish_journal()
            finally:workflow_context.CURRENT.reset(marker)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT state,reported_input,reported_output FROM provider_attempts_v1').fetchone(),('REPORTED',5,6))
            self.assertNotIn(b'private text',Path(path).read_bytes())
            self.assertNotIn(b'private model output',Path(path).read_bytes())

class ConnectedProviderProcessTest(unittest.TestCase):
    def test_killed_during_provider_call_preserves_dispatch_uncertainty(self):
        import concurrent.futures
        import socket
        import subprocess
        import sys
        import httpx
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=root/'db.sqlite';marker=root/'dispatched';server_script=root/'server.py'
            fixtures=Path(__file__).resolve().parents[2]/'data/fixtures/independent_catalog'
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json','--mapping',str(fixtures/'mapping.json'),
                '--restaurants',str(fixtures/'restaurants.json'),'--dishes',str(fixtures/'dishes.json'),'--source','independent-synthetic-v1',
                '--availability','strict','--database',str(db),'--audit',str(root/'audit.json')],check=True,stdout=subprocess.DEVNULL)
            server_script.write_text('''import asyncio,os,sys,uvicorn\nfrom pathlib import Path\nfrom tools.connected_flagship_acceptance import serve\noriginal=uvicorn.run\ndef run(*a,**k):\n from backend import groq\n async def blocked(*args):\n  Path(os.environ["PROVIDER_MARKER"]).touch()\n  await asyncio.sleep(60)\n groq.complete=blocked\n return original(*a,**k)\nuvicorn.run=run\nserve(sys.argv[1],int(sys.argv[2]))\n''')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            # Do not inherit provider credentials or unrelated test settings.
            # A script executed from a temporary directory also needs the
            # project explicitly on its import path during test discovery.
            env={'PATH':os.environ.get('PATH',os.defpath),'HOME':directory,
                 'PYTHONPATH':str(Path(__file__).resolve().parents[2]),'NO_PROXY':'*',
                 'PROVIDER_MARKER':str(marker),'TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT':'100000',
                 'TWIGGY_WORKFLOW_RESERVED_OUTPUT_TOKENS':'32','PYTHONDONTWRITEBYTECODE':'1'}
            server=subprocess.Popen([sys.executable,str(server_script),str(db),str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            try:
                for _ in range(150):
                    if server.poll() is not None:raise RuntimeError('Synthetic server exited: '+server.stderr.read().decode(errors='replace')[-2000:])
                    try:
                        if httpx.get(base+'/ready',timeout=.3).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:raise RuntimeError('Synthetic server did not become ready')
                profile={'diet':'veg','allergens':[],'city':'Mysuru','address':'Synthetic fixture','budget':999}
                credentials={'username':'attempt_owner','password':'synthetic-password-only'}
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                        request=executor.submit(client.post,'/api/genie/chat',json={'message':'Please add lentil rice.'})
                        for _ in range(150):
                            if marker.exists():break
                            if request.done():self.fail('Chat finished before provider dispatch')
                            time.sleep(.05)
                        else:self.fail('Synthetic provider was not called')
                        server.kill();server.wait(timeout=5)
                        server.stderr.close()
                        try:request.result(timeout=5)
                        except httpx.HTTPError:pass
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT state FROM provider_attempts_v1').fetchall(),[('DISPATCH_POSSIBLE',)])
                    self.assertEqual(sql.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],0)
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                restart_env={**env,'TWIGGY_DEV_DB':str(db),'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                             'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1'}
                server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=restart_env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                for _ in range(150):
                    if server.poll() is not None:raise RuntimeError('Restarted server exited: '+server.stderr.read().decode(errors='replace')[-2000:])
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:raise RuntimeError('Restarted server did not become ready')
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=10) as client:
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    state=client.get('/api/genie/state').json()
                    self.assertEqual(state['cart']['items'],[])
                    self.assertIsNone(state['order_id'])
                    items=client.get('/api/genie/provider-workflows').json()['workflows']
                    self.assertEqual(len(items),1)
                    self.assertEqual(items[0]['latest_attempt'],'DISPATCH_POSSIBLE')
                    self.assertFalse(items[0]['continuation_available'])
                other={'username':'attempt_other','password':'synthetic-password-only'}
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=10) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**other,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=other).status_code,200)
                    self.assertEqual(client.get('/api/genie/provider-workflows').json()['workflows'],[])
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT state FROM provider_attempts_v1').fetchall(),[('DISPATCH_POSSIBLE',)])
                print('synthetic HTTP/MCP process termination and restart: provider outcome unresolved, cart operations 0, orders 0')
            finally:
                if server.poll() is None:server.kill();server.wait(timeout=5)
                if server.stderr is not None:server.stderr.close()
