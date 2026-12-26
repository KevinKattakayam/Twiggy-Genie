"""Owner-scoped synthetic discovery checkpoints and restart recovery."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from backend import cart_lifecycle, commerce, request_checkpoint, request_intelligence as ri, request_store
from backend.catalog import mapped_records, validate_canonical
from backend.dev_api import connect
from tools.import_catalog import _database

FIXTURE=Path(__file__).resolve().parents[2]/'data/fixtures/independent_catalog'


def make_db(path):
    raw={name:json.loads((FIXTURE/(name+'.json')).read_text()) for name in ('restaurants','dishes')}
    mapping=json.loads((FIXTURE/'mapping.json').read_text())
    catalog=validate_canonical(mapped_records(raw,mapping),source='independent-synthetic-v1',availability_policy='strict')[0]
    _database(path,catalog,'independent-synthetic-v1','synthetic')


class RequestCheckpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.db=str(Path(self.tmp.name)/'db.sqlite3')
        make_db(self.db)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','["peanut"]','Mysuru',500),(2,'veg','[]','Mysuru',500)])
        state=ri.RequestState(revision=1,requirements=[ri.Requirement(field='quantity',value=1,scope='request',source='conversation',revision=1,review='unreviewed')],search=ri.SearchScope(food_query='lentil'))
        self.id=request_store.create(self.db,1,state.model_dump())['request_id']

    def test_owner_revision_deletion_and_no_cart_change(self):
        saved=request_checkpoint.list_owner(self.db,1);self.assertEqual(len(saved),1)
        self.assertEqual(request_checkpoint.list_owner(self.db,2),[])
        with self.assertRaises(commerce.Rejected):request_checkpoint.authorize_resume(self.db,2,self.id,1)
        result=request_checkpoint.authorize_resume(self.db,1,self.id,1)
        self.assertFalse(result['state_changed']);self.assertFalse(result['selection_authorized'])
        with self.assertRaises(commerce.Rejected):request_checkpoint.delete(self.db,2,self.id,1)
        request_checkpoint.delete(self.db,1,self.id,1)
        with self.assertRaises(commerce.Rejected):request_store.read(self.db,1,self.id)
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{});self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_expired_purge_removes_only_the_owners_expired_draft(self):
        state=ri.RequestState(revision=1,requirements=[],search=ri.SearchScope(food_query='lentil'))
        other=request_store.create(self.db,2,state.model_dump())['request_id']
        with connect(self.db) as db:
            db.execute('UPDATE request_checkpoints_v1 SET expires_at=0 WHERE request_id IN (?,?)',(self.id,other))
            db.execute('UPDATE commerce_requests SET expires_at=0 WHERE request_id IN (?,?)',(self.id,other))
        self.assertEqual(request_checkpoint.purge_expired(self.db,1),{'deleted':1,'has_more':False})
        with connect(self.db) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM commerce_requests WHERE request_id=?',(self.id,)).fetchone())
            self.assertIsNotNone(db.execute('SELECT 1 FROM commerce_requests WHERE request_id=?',(other,)).fetchone())

    def test_revision_cas_and_spice_preservation(self):
        batch={'expected_revision':1,'edits':[{'operation':'add','field':'max_spice_level','value':2}]}
        def edit():
            try:request_store.edit_draft(self.db,1,self.id,batch);return 'applied'
            except commerce.Rejected:return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(lambda _:edit(),range(2)))
        self.assertEqual(sorted(outcomes),['applied','rejected'])
        saved=request_checkpoint.list_owner(self.db,1)[0]
        self.assertEqual((saved['request_revision'],saved['checkpoint_revision']),(2,2))
        with self.assertRaises(commerce.Rejected):request_checkpoint.authorize_resume(self.db,1,self.id,1)
        self.assertEqual(request_checkpoint.authorize_resume(self.db,1,self.id,2)['request_revision'],2)
        state=request_store.read(self.db,1,self.id)['state']
        self.assertEqual(next(r['value'] for r in state['requirements'] if r['field']=='max_spice_level'),2)

    def test_changed_restrictions_and_catalog_reversion_require_fresh_search(self):
        with connect(self.db) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=1',('["peanut","soy"]',))
            original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original+' ',))
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))
        result=request_checkpoint.authorize_resume(self.db,1,self.id,1)
        self.assertTrue(result['state_changed']);self.assertTrue(result['requires_fresh_search'])
        self.assertFalse(result['selection_authorized'])

    def test_pending_cart_operation_blocks_resume_until_authoritative_reconciliation(self):
        operation='synthetic_checkpoint_op_001';workflow='synthetic_checkpoint_wf_001'
        cart_lifecycle.prepare(self.db,1,operation,workflow,'ck-103',1,0)
        cart_lifecycle.dispatch(self.db,1,operation)
        with self.assertRaises(commerce.Rejected):request_checkpoint.authorize_resume(self.db,1,self.id,1)
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,operation)['status'],'NOT_COMMITTED')
        self.assertTrue(request_checkpoint.authorize_resume(self.db,1,self.id,1)['requires_fresh_search'])

    def test_stale_worker_cannot_checkpoint_a_new_draft(self):
        from backend import workflow_context, workflow_lease
        ctx=workflow_context.Workflow.start(1,estimated_token_limit=500,reserved_output_tokens=10)
        ctx.journal_path=self.db;ctx.journal_session='synthetic-session';ctx.admit_provider_request({'message':'synthetic'},1024)
        ctx.begin_attempt('groq','model');ctx.attempt_transition('DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        ctx.record_usage({'in':5,'out':6},'in','out')
        marker=workflow_context.CURRENT.set(ctx)
        try:
            state=ri.RequestState(revision=1,requirements=[],search=ri.SearchScope(food_query='lentil'))
            created=request_store.create(self.db,1,state.model_dump())['request_id']
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT workflow_id FROM request_checkpoints_v1 WHERE request_id=?',(created,)).fetchone()[0],ctx.workflow_id)
            workflow_lease.release(self.db,ctx.workflow_id,1,None,ctx.worker_id,ctx.lease_fence)
            workflow_lease.acquire(self.db,ctx.workflow_id,1,'synthetic-session',None,'replacement_worker_12345')
            with self.assertRaises(commerce.Rejected):request_store.create(self.db,1,state.model_dump())
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM commerce_requests WHERE user_id=1').fetchone()[0],2)
        finally:workflow_context.CURRENT.reset(marker)

    def test_linked_unknown_mutation_blocks_search_recovery(self):
        from backend import workflow_context, durable_provider_attempts as journal, genie
        from fastapi import HTTPException
        from starlette.requests import Request
        from unittest.mock import patch
        ctx=workflow_context.Workflow.start(1,estimated_token_limit=500,reserved_output_tokens=10)
        ctx.journal_path=self.db;ctx.journal_session='synthetic-session';ctx.admit_provider_request({'message':'synthetic'},1024)
        ctx.begin_attempt('groq','model');ctx.attempt_transition('DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        ctx.record_usage({'in':5,'out':6},'in','out')
        marker=workflow_context.CURRENT.set(ctx)
        try:
            state=ri.RequestState(revision=1,requirements=[],search=ri.SearchScope(food_query='lentil'))
            created=request_store.create(self.db,1,state.model_dump())['request_id']
            journal.admit_tool(self.db,ctx.workflow_id,1,'synthetic-session',None,'add_to_cart',5,lease=ctx.lease_identity())
        finally:workflow_context.CURRENT.reset(marker)
        with self.assertRaises(commerce.Rejected):request_checkpoint.authorize_resume(self.db,1,created,1)
        async def legacy_path():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            request=Request({'type':'http','method':'POST','scheme':'http','path':'/','query_string':b'','headers':[]})
            with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'), \
                 patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=session):
                with self.assertRaises(HTTPException) as denied:
                    await genie.resume_commerce_request(created,genie.ResumeRequest(expected_revision=1),request,'1','owner')
                self.assertEqual(denied.exception.status_code,409)
        asyncio.run(legacy_path())

    def test_unknown_provider_is_reported_but_never_replayed_by_checkpoint(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(1,estimated_token_limit=500,reserved_output_tokens=10)
        ctx.journal_path=self.db;ctx.journal_session='synthetic-session';ctx.admit_provider_request({'message':'synthetic'},1024)
        ctx.begin_attempt('groq','model')
        marker=workflow_context.CURRENT.set(ctx)
        try:
            state=ri.RequestState(revision=1,requirements=[],search=ri.SearchScope(food_query='lentil'))
            created=request_store.create(self.db,1,state.model_dump())['request_id']
        finally:workflow_context.CURRENT.reset(marker)
        self.assertTrue(request_checkpoint.authorize_resume(self.db,1,created,1)['previous_provider_unresolved'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1 WHERE workflow_id=?',(ctx.workflow_id,)).fetchone()[0],1)

    def test_malformed_checkpoint_metadata_fails_closed(self):
        with connect(self.db) as db:db.execute("UPDATE request_checkpoints_v1 SET state_fingerprint='invalid' WHERE request_id=?",(self.id,))
        with self.assertRaises(commerce.Rejected):request_checkpoint.authorize_resume(self.db,1,self.id,1)

    def test_missing_linked_workflow_evidence_fails_closed(self):
        with connect(self.db) as db:
            db.execute("UPDATE request_checkpoints_v1 SET workflow_id='missing_workflow_reference' WHERE request_id=?",(self.id,))
        with self.assertRaises(commerce.Rejected):request_checkpoint.authorize_resume(self.db,1,self.id,1)


class RequestCheckpointProcessTest(unittest.TestCase):
    def test_sigkill_restart_owner_resumes_fresh_http_mcp_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=root/'catalog.sqlite';make_db(str(db))
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={'PATH':os.environ.get('PATH',os.defpath),'HOME':directory,'NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1',
                 'TWIGGY_DEV_DB':str(db),'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                 'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1'}
            server=None
            def start():
                process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                for _ in range(150):
                    if process.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait();raise RuntimeError('Synthetic server readiness timeout')
            credentials={'username':'checkpoint_owner','password':'synthetic-password-only'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','address':'Synthetic address','budget':500}
            try:
                server=start()
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    chat=client.post('/api/genie/chat',json={'message':'find vegetarian Golden Lentil Millet without soy'})
                    self.assertEqual(chat.status_code,200)
                    saved=client.get('/api/genie/request-checkpoints');self.assertEqual(saved.status_code,200)
                    entries=saved.json()['checkpoints'];self.assertEqual(len(entries),1)
                    checkpoint=entries[0]
                    edited=client.post('/api/genie/requests/'+checkpoint['request_id']+'/refine',json={
                        'expected_revision':checkpoint['request_revision'],
                        'edits':[{'operation':'add','field':'max_spice_level','value':2}]})
                    self.assertEqual(edited.status_code,200,edited.text)
                    checkpoint=client.get('/api/genie/request-checkpoints').json()['checkpoints'][0]
                server.kill();server.wait(timeout=5);self.assertEqual(server.returncode,-signal.SIGKILL);server.stderr.close();server=None
                with sqlite3.connect(db) as sql:sql.execute("UPDATE users SET allergens='[\"peanut\",\"milk\"]' WHERE id=(SELECT user_id FROM accounts WHERE username='checkpoint_owner')")
                server=start()
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    saved=client.get('/api/genie/request-checkpoints').json()['checkpoints']
                    self.assertEqual(saved[0]['request_id'],checkpoint['request_id'])
                    response=client.post('/api/genie/request-checkpoints/'+checkpoint['request_id']+'/resume',json={'expected_checkpoint_revision':checkpoint['checkpoint_revision']})
                    self.assertEqual(response.status_code,200,response.text)
                    data=response.json();self.assertEqual(data['status'],'OK')
                    self.assertTrue(data['resumed_from_checkpoint']);self.assertFalse(data['prior_approval_restored'])
                    self.assertTrue(data['read_only'])
                    self.assertTrue(data['checkpoint_state_changed'])
                    self.assertEqual(data['request_requirements']['values']['max_spice_level'],2)
                    self.assertTrue(all(item.get('spice_level',0)<=2 for item in data['candidates'] if item['status'] in ('VERIFIED','CONDITIONAL')))
                other={'username':'checkpoint_other','password':'synthetic-password-only'}
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    self.assertEqual(client.post('/api/genie/signup',json={**other,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=other).status_code,200)
                    self.assertEqual(client.get('/api/genie/request-checkpoints').json()['checkpoints'],[])
                    denied=client.post('/api/genie/request-checkpoints/'+checkpoint['request_id']+'/resume',json={'expected_checkpoint_revision':checkpoint['checkpoint_revision']})
                    self.assertEqual(denied.status_code,409)
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            finally:
                if server is not None:
                    if server.poll() is None:server.kill();server.wait(timeout=5)
                    if server.stderr is not None:server.stderr.close()
