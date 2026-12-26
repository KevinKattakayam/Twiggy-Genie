"""Revision-bound owner clarification, without restoring commerce authority."""
from hashlib import sha256
import multiprocessing
from pathlib import Path
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import httpx
from backend import approval_workflow_fences, commerce, request_checkpoint, request_intelligence as ri, request_store
from backend.dev_api import connect
from backend.tests.test_request_checkpoint import make_db

TOKEN='synthetic-clarification-bearer'
SESSION='synthetic-clarification-session'


def _competing_resume(path,request_id,authority,barrier,queue):
    batch={'expected_revision':1,'edits':[{'operation':'add','field':'budget_scope','value':'food_subtotal'}]}
    barrier.wait(10)
    try:
        request_checkpoint.continue_clarification(path,1,request_id,1,batch,bearer=TOKEN,session=SESSION,authority=authority)
        queue.put('committed')
    except commerce.Rejected:queue.put('rejected')


class ClarificationContinuationTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=str(Path(self.tmp.name)/'test.sqlite');make_db(self.db)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','["peanut"]','Mysuru',500),(2,'veg','[]','Mysuru',500)])
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,1)',(sha256(TOKEN.encode()).hexdigest(),))
        requirements=[ri.Requirement(field=field,value=value,scope='request',source='conversation',revision=1,review='unreviewed')
                      for field,value in [('quantity',1),('budget_paise',45000),('allergens',['soy']),('max_spice_level',2)]]
        state=ri.RequestState(revision=1,requirements=requirements,unresolved=['budget_scope'],search=ri.SearchScope(food_query='lentil'))
        self.id=request_store.create(self.db,1,state.model_dump())['request_id']
        self.batch={'expected_revision':1,'edits':[{'operation':'add','field':'budget_scope','value':'food_subtotal'}]}

    def authority(self):return approval_workflow_fences.start(self.db,1,SESSION)
    def apply(self,authority=None,**kwargs):
        return request_checkpoint.continue_clarification(self.db,kwargs.get('uid',1),self.id,kwargs.get('revision',1),self.batch,
            bearer=kwargs.get('bearer',TOKEN),session=kwargs.get('session',SESSION),authority=authority or self.authority())

    def test_clarification_preserves_requirements_and_never_authorizes(self):
        result=self.apply();self.assertEqual(result['revision'],2);self.assertEqual(result['checkpoint_revision'],2)
        self.assertFalse(result['selection_authorized']);self.assertFalse(result['prior_approval_restored'])
        self.assertFalse(result['cart_changed']);self.assertTrue(result['requires_fresh_review'])
        values={x['field']:x['value'] for x in result['state']['requirements']}
        self.assertEqual(values,{'quantity':1,'budget_paise':45000,'allergens':['soy'],'max_spice_level':2,'budget_scope':'food_subtotal'})
        self.assertIn('peanut',result['composition']['allergens']);self.assertIn('soy',result['composition']['allergens'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT stage FROM request_checkpoints_v1 WHERE request_id=?',(self.id,)).fetchone()[0],'READY')

    def test_competing_resumes_only_apply_once(self):
        authorities=[self.authority(),self.authority()]
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        children=[ctx.Process(target=_competing_resume,args=(self.db,self.id,authority,barrier,queue)) for authority in authorities]
        for child in children:child.start()
        try:
            for child in children:child.join(20)
            self.assertTrue(all(child.exitcode==0 for child in children))
            self.assertEqual(sorted([queue.get(timeout=3),queue.get(timeout=3)]),['committed','rejected'])
        finally:
            for child in children:
                if child.is_alive():child.kill();child.join(5)
            queue.close()
        self.assertEqual(request_store.read(self.db,1,self.id)['revision'],2)

    def test_owner_session_lease_expiry_and_checkpoint_revision(self):
        authority=self.authority()
        for kw in ({'uid':2},{'session':'another-session'},{'bearer':'bad-bearer'},{'revision':2}):
            with self.subTest(kw=kw),self.assertRaises(commerce.Rejected):self.apply(authority,**kw)
        with connect(self.db) as db:db.execute('UPDATE workflow_leases_v1 SET expires_at=0 WHERE workflow_id=?',(authority[0],))
        with self.assertRaises(commerce.Rejected):self.apply(authority)
        self.assertEqual(request_store.read(self.db,1,self.id)['revision'],1)

    def test_expired_cancelled_and_changed_account_restriction(self):
        authority=self.authority()
        with connect(self.db) as db:db.execute('UPDATE request_checkpoints_v1 SET expires_at=0 WHERE request_id=?',(self.id,))
        with self.assertRaises(commerce.Rejected):self.apply(authority)
        with connect(self.db) as db:
            db.execute('UPDATE request_checkpoints_v1 SET expires_at=(SELECT expires_at FROM commerce_requests WHERE request_id=?) WHERE request_id=?',(self.id,self.id))
            db.execute('UPDATE users SET allergens=? WHERE id=1',('["peanut","milk"]',))
        result=self.apply(authority);self.assertTrue(result['state_changed'])
        self.assertIn('milk',result['composition']['allergens'])
        with self.assertRaises(commerce.Rejected):self.apply(authority)

    def test_linked_cancelled_workflow_never_reactivated(self):
        previous=self.authority();fresh=self.authority()
        with connect(self.db) as db:
            db.execute('UPDATE request_checkpoints_v1 SET workflow_id=? WHERE request_id=?',(previous[0],self.id))
            db.execute('INSERT INTO provider_workflow_controls_v1 VALUES(?,?)',(previous[0],1))
        with self.assertRaises(commerce.Rejected):self.apply(fresh)
        self.assertEqual(request_store.read(self.db,1,self.id)['revision'],1)

    def test_unresolved_provider_is_not_replayed_or_silently_resumed(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(1,estimated_token_limit=500,reserved_output_tokens=10)
        ctx.journal_path=self.db;ctx.journal_session='synthetic-previous-session'
        ctx.admit_provider_request({'message':'synthetic'},1024);ctx.begin_attempt('groq','model')
        with connect(self.db) as db:db.execute('UPDATE request_checkpoints_v1 SET workflow_id=? WHERE request_id=?',(ctx.workflow_id,self.id))
        with self.assertRaises(commerce.Rejected):self.apply()
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1 WHERE workflow_id=?',(ctx.workflow_id,)).fetchone()[0],1)
        self.assertEqual(request_store.read(self.db,1,self.id)['revision'],1)


class ClarificationHTTPRestartTest(unittest.TestCase):
    def test_actual_server_kill_reauth_and_clarification_correction(self):
        with tempfile.TemporaryDirectory() as directory:
            db=str(Path(directory)/'catalog.sqlite');make_db(db)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={'PATH':os.environ.get('PATH',os.defpath),'HOME':directory,'NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1',
                 'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                 'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1'}
            server=None
            def start():
                process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
                                         env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(150):
                    if process.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait(timeout=5);raise RuntimeError('Synthetic server readiness timeout')
            credentials={'username':'clarification_owner','password':'synthetic-password-only'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','address':'Synthetic address','budget':500}
            try:
                server=start()
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    self.assertEqual(client.post('/api/genie/chat',json={'message':'find vegetarian Golden Lentil Millet without soy'}).status_code,200)
                    saved=client.get('/api/genie/request-checkpoints').json()['checkpoints'];self.assertEqual(len(saved),1)
                    cid=saved[0]['request_id']
                    edited=client.post('/api/genie/requests/'+cid+'/refine',json={'expected_revision':saved[0]['request_revision'],
                        'edits':[{'operation':'add','field':'max_spice_level','value':2},
                                 {'operation':'add','field':'budget_paise','value':45000}]})
                    self.assertEqual(edited.status_code,200,edited.text)
                    original_state=edited.json()['state']
                    saved=client.get('/api/genie/request-checkpoints').json()['checkpoints'][0]
                    self.assertEqual(saved['stage'],'AWAITING_CLARIFICATION')
                server.kill();server.wait(timeout=5);self.assertEqual(server.returncode,-signal.SIGKILL);server=None
                with sqlite3.connect(db) as sql:
                    sql.execute("UPDATE users SET allergens='[\"peanut\",\"milk\"]' WHERE id=(SELECT user_id FROM accounts WHERE username='clarification_owner')")
                server=start()
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    cart=client.get('/api/genie/state').json()['cart']
                    added=client.post('/api/genie/cart',json={'dish_id':'ck-103','quantity':1,'operation':'add','expected_cart_version':cart['cart_version']})
                    self.assertEqual(added.status_code,200,added.text);self.assertEqual(added.json()['result']['status'],'OK')
                    old_preview=client.post('/api/genie/preview',json={}).json()
                    self.assertEqual(old_preview['status'],'OK');old_review=old_preview['preview']['review_id']
                    edits=[{'operation':'add','field':'budget_scope','value':'food_subtotal'}]
                    if 'quantity_provenance' in original_state['unresolved']:
                        has_quantity=any(item['field']=='quantity' for item in original_state['requirements'])
                        edits.append({'operation':'replace' if has_quantity else 'add','field':'quantity','value':1})
                    body={'expected_checkpoint_revision':saved['checkpoint_revision'],
                          'batch':{'expected_revision':saved['request_revision'],'edits':edits}}
                    response=client.post('/api/genie/request-checkpoints/'+cid+'/clarify',json=body)
                    self.assertEqual(response.status_code,200,response.text);value=response.json()
                    self.assertTrue(value['state_changed']);self.assertFalse(value['selection_authorized'])
                    self.assertFalse(value['prior_approval_restored']);self.assertTrue(value['requires_fresh_review'])
                    self.assertEqual(next(r['value'] for r in value['state']['requirements'] if r['field']=='max_spice_level'),2)
                    self.assertIn('peanut',value['composition']['allergens']);self.assertIn('milk',value['composition']['allergens'])
                    stale=client.post('/api/genie/approve',json={'stage':'order','review_id':old_review})
                    self.assertEqual(stale.status_code,200,stale.text);self.assertEqual(stale.json()['status'],'REJECTED')
                    self.assertEqual(client.post('/api/genie/request-checkpoints/'+cid+'/clarify',json=body).status_code,409)
                    fresh=client.post('/api/genie/request-checkpoints/'+cid+'/resume',json={'expected_checkpoint_revision':value['checkpoint_revision']})
                    self.assertEqual(fresh.status_code,200,fresh.text);evidence=fresh.json()
                    self.assertEqual(evidence['status'],'OK');self.assertFalse(evidence['prior_approval_restored'])
                    self.assertEqual(evidence['request_intelligence']['composition']['status'],'READY')
                    review=client.post('/api/genie/recommendations/requirements/review',json={'context_id':evidence['context_id'],
                        'request_id':cid,'expected_revision':value['revision'],'expected_cart_version':evidence['cart_version']})
                    self.assertEqual(review.status_code,200,review.text);proposals=review.json()['proposals'];self.assertTrue(proposals)
                    applied=client.post('/api/genie/proposals/apply',json={'proposal_id':proposals[0]['proposal_id']})
                    self.assertEqual(applied.status_code,200,applied.text);self.assertEqual(applied.json()['status'],'OK')
                other={'username':'clarification_other','password':'synthetic-password-only'}
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**other,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=other).status_code,200)
                    self.assertEqual(client.post('/api/genie/request-checkpoints/'+cid+'/clarify',json=body).status_code,409)
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT count(*) FROM cart_items').fetchone()[0],1)
                    self.assertEqual(sql.execute('SELECT sum(quantity) FROM cart_items').fetchone()[0],1)
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            finally:
                if server is not None and server.poll() is None:server.kill();server.wait(timeout=5)
