"""Synthetic local transaction, recovery, and fencing tests for cart edits."""
from hashlib import sha256
from pathlib import Path
import multiprocessing
import json
import signal
import sqlite3
import tempfile
import time
import unittest

from backend import accounts, cart_edit_journal as edits, commerce, recovery, workflow_lease
from backend import durable_provider_attempts as provider
from backend.dev_api import connect, initialize
from backend.tests.test_commerce import FIXTURE

WORKFLOW = 'synthetic_edit_workflow_01'
SESSION = 'synthetic-edit-session'
WORKER = 'synthetic_edit_worker_01'
NEW_WORKER = 'synthetic_edit_worker_02'


def _commit_then_wait(path, operation, op_id, version, queue):
    edits.apply(path, 1, op_id, WORKFLOW, 'd4', 2 if operation == 'set' else 1, operation, version)
    queue.put('committed')
    time.sleep(30)


def _competing_prepare(path, barrier, queue, operation_id):
    barrier.wait()
    try:
        queue.put(edits.prepare(path, 1, operation_id, WORKFLOW, 'd4', 2, 'set', 1))
    except edits.Conflict:
        queue.put('REJECTED')


class CartEditJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / 'synthetic.sqlite')
        initialize(self.path)
        with connect(self.path) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL, PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                           [(1, 'veg', '["peanut"]', 'Pune', 500), (2, 'veg', '[]', 'Pune', 500)])
        commerce.setup(self.path, FIXTURE)
        recovery.setup(self.path)
        accounts.migration(self.path)
        commerce.update_cart(self.path, 1, FIXTURE, 'd4', 1, 'add', None, None, None, None, False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_migration_and_identified_replay_and_conflict(self):
        accounts.migration(self.path)
        op = 'synthetic_edit_operation_01'
        self.assertEqual(edits.prepare(self.path, 1, op, WORKFLOW, 'd4', 2, 'set', 1), 'PREPARED')
        edits.dispatch(self.path, 1, op)
        result = edits.apply(self.path, 1, op, WORKFLOW, 'd4', 2, 'set', 1)
        self.assertEqual(result['operation']['result_quantity'], 2)
        self.assertEqual(edits.reconcile(self.path, 1, op)['result_cart_version'], 2)
        replay = edits.apply(self.path, 1, op, WORKFLOW, 'd4', 2, 'set', 1)
        self.assertTrue(replay['operation']['replayed'])
        with self.assertRaises(edits.Conflict):
            edits.apply(self.path, 1, op, WORKFLOW, 'd4', 3, 'set', 1)
        self.assertEqual(edits.reconcile(self.path, 2, op), {'status': 'UNKNOWN'})
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_edit_dispatch_v1').fetchone()[0], 1)

    def test_stale_fence_rejected_and_noncommit_terminal(self):
        provider.create(self.path, WORKFLOW, 1, SESSION, None, time.time()+60, 3, 100)
        fence = workflow_lease.acquire(self.path, WORKFLOW, 1, SESSION, None, WORKER)
        old = (sha256(WORKER.encode()).hexdigest(), fence)
        op = 'synthetic_edit_operation_02'
        edits.prepare(self.path, 1, op, WORKFLOW, 'd4', 1, 'remove', 1, expected_lease=old)
        edits.dispatch(self.path, 1, op)
        workflow_lease.release(self.path, WORKFLOW, 1, None, WORKER, fence)
        newer = workflow_lease.acquire(self.path, WORKFLOW, 1, SESSION, None, NEW_WORKER)
        self.assertGreater(newer, fence)
        with self.assertRaises(edits.Conflict):
            edits.apply(self.path, 1, op, WORKFLOW, 'd4', 1, 'remove', 1)
        self.assertEqual(edits.reconcile(self.path, 1, op)['status'], 'NOT_COMMITTED')
        with self.assertRaises(edits.Conflict):
            edits.apply(self.path, 1, op, WORKFLOW, 'd4', 1, 'remove', 1)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0], 1)

    def test_competing_processes_only_one_edit_is_prepared(self):
        ctx = multiprocessing.get_context('spawn')
        barrier, queue = ctx.Barrier(2), ctx.Queue()
        workers = [ctx.Process(target=_competing_prepare, args=(self.path, barrier, queue, operation))
                   for operation in ('synthetic_edit_compete_01', 'synthetic_edit_compete_02')]
        for worker in workers:
            worker.start()
        try:
            for worker in workers:
                worker.join(15)
            self.assertTrue(all(worker.exitcode == 0 for worker in workers))
            self.assertEqual(sorted(queue.get(timeout=3) for _ in workers), ['PREPARED', 'REJECTED'])
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM cart_edit_dispatch_v1').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0], 1)
        finally:
            for worker in workers:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(5)
            queue.close()

    def test_changed_allergen_fails_increase_but_allows_reduction(self):
        op = 'synthetic_edit_allergen_01'
        edits.prepare(self.path, 1, op, WORKFLOW, 'd4', 2, 'set', 1)
        edits.dispatch(self.path, 1, op)
        with connect(self.path) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=1', ('["milk"]',))
            catalog = json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    if dish['id'] == 'd4':
                        dish['allergens'] = ['milk']
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (commerce.canonical(catalog),))
        with self.assertRaises(commerce.Rejected):
            edits.apply(self.path, 1, op, WORKFLOW, 'd4', 2, 'set', 1)
        self.assertEqual(edits.reconcile(self.path, 1, op)['status'], 'NOT_COMMITTED')
        remove = 'synthetic_edit_allergen_02'
        edits.prepare(self.path, 1, remove, WORKFLOW, 'd4', 1, 'remove', 1)
        edits.dispatch(self.path, 1, remove)
        self.assertEqual(edits.apply(self.path, 1, remove, WORKFLOW, 'd4', 1, 'remove', 1)['items'], [])

    def test_actual_process_kill_after_commit_before_ack(self):
        ctx = multiprocessing.get_context('spawn')
        for operation, op_id, version in [('set', 'synthetic_edit_operation_03', 1),
                                          ('remove', 'synthetic_edit_operation_04', 2)]:
            quantity = 2 if operation == 'set' else 1
            edits.prepare(self.path, 1, op_id, WORKFLOW, 'd4', quantity, operation, version)
            edits.dispatch(self.path, 1, op_id)
            queue = ctx.Queue()
            worker = ctx.Process(target=_commit_then_wait, args=(self.path, operation, op_id, version, queue))
            worker.start()
            try:
                self.assertEqual(queue.get(timeout=15), 'committed')
                worker.kill()
                worker.join(5)
                self.assertEqual(worker.exitcode, -signal.SIGKILL)
                self.assertEqual(edits.reconcile(self.path, 1, op_id)['status'], 'COMMITTED')
                self.assertTrue(edits.apply(self.path, 1, op_id, WORKFLOW, 'd4', quantity, operation, version)['operation']['replayed'])
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(5)
                queue.close()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items WHERE user_id=1').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT version FROM cart_settings WHERE user_id=1').fetchone()[0], 3)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_edit_dispatch_v1 WHERE state="COMMITTED"').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0], 0)


class CartEditApplicationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        CartEditJournalTest.setUp(self)

    def tearDown(self):
        CartEditJournalTest.tearDown(self)

    async def test_owner_identified_edit_and_pending_recovery_route(self):
        import asyncio
        from unittest.mock import patch
        from starlette.requests import Request
        from backend import genie
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/cart','query_string':b'','headers':[]})
        token='synthetic-manual-session-token'
        with connect(self.path) as db:db.execute('INSERT INTO tokens VALUES(?,?)',(sha256(token.encode()).hexdigest(),1))
        session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW','token':token}
        operation='synthetic_route_edit_001'
        body=genie.CartEdit(dish_id='d4',quantity=2,operation='set',expected_cart_version=1,operation_id=operation,workflow_id=WORKFLOW)
        with patch.object(genie,'DB',self.path),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value=session):
            response=await genie.edit_cart(body,request,'1','owner')
            self.assertEqual(response['result']['status'],'OK')
            self.assertEqual(response['cart']['items'][0]['quantity'],2)
            again=await genie.edit_cart(body,request,'1','owner')
            self.assertEqual(again['result']['status'],'OK')
            self.assertEqual((await genie.cart_operation_status(operation,request,'1','owner'))['status'],'COMMITTED')
            self.assertEqual((await genie.reconcile_cart_operation(operation,request,'1','owner'))['status'],'COMMITTED')
            self.assertEqual((await genie.pending_cart_operations(request,'1','owner'))['operations'],[])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_edit_dispatch_v1').fetchone()[0],1)

    async def test_manual_route_rechecks_revocation_at_mutation_boundary(self):
        import asyncio
        from unittest.mock import patch
        from fastapi import HTTPException
        from starlette.requests import Request
        from backend import genie
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/cart','query_string':b'','headers':[]})
        token='synthetic-manual-session-token'
        digest=sha256(token.encode()).hexdigest()
        with connect(self.path) as db:db.execute('INSERT INTO tokens VALUES(?,?)',(digest,1))
        session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW','token':token}
        original=edits.dispatch
        def revoke_after_dispatch(*args,**kwargs):
            original(*args,**kwargs)
            with connect(self.path) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(digest,))
        operation='synthetic_route_revoked_001'
        body=genie.CartEdit(dish_id='d4',quantity=2,operation='set',expected_cart_version=1,operation_id=operation,workflow_id=WORKFLOW)
        with patch.object(genie,'DB',self.path),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value=session),patch.object(edits,'dispatch',side_effect=revoke_after_dispatch):
            with self.assertRaises(HTTPException) as rejected:await genie.edit_cart(body,request,'1','owner')
            self.assertEqual(rejected.exception.status_code,409)
            with self.assertRaises(HTTPException) as denied:await genie.pending_cart_operations(request,'1','owner')
            self.assertEqual(denied.exception.status_code,401)
            with self.assertRaises(HTTPException):await genie.reconcile_cart_operation(operation,request,'1','owner')
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],1)

class CartEditHTTPIntegrationTest(unittest.TestCase):
    def test_authenticated_http_edit_restart_and_owner_isolation(self):
        import os
        import socket
        import subprocess
        import sys
        import httpx
        with tempfile.TemporaryDirectory() as directory:
            db=str(Path(directory)/'http.sqlite3')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1'}
            def start():
                process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Application exited before readiness')
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait(timeout=5);raise RuntimeError('Application readiness timeout')
            process=start()
            try:
                profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                creds=[{'username':'journal_owner','password':'synthetic-password-only'}, {'username':'journal_other','password':'synthetic-password-only'}]
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=15) as owner, httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=15) as other:
                    for client,credential in zip((owner,other),creds):
                        self.assertEqual(client.post('/api/genie/signup',json={**credential,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credential).status_code,200)
                    version=owner.get('/api/genie/state').json()['cart']['cart_version']
                    added=owner.post('/api/genie/cart',json={'dish_id':'d4','quantity':1,'operation':'add','expected_cart_version':version})
                    self.assertEqual(added.status_code,200);self.assertEqual(added.json()['result']['status'],'OK')
                    version=added.json()['cart']['cart_version']
                    operation='synthetic_http_edit_00001'
                    body={'dish_id':'d4','quantity':2,'operation':'set','expected_cart_version':version,'operation_id':operation,'workflow_id':WORKFLOW}
                    edited=owner.post('/api/genie/cart',json=body)
                    self.assertEqual(edited.status_code,200);self.assertEqual(edited.json()['cart']['items'][0]['quantity'],2)
                    process.kill();process.wait(timeout=10);process=start()
                    for client,credential in zip((owner,other),creds):self.assertEqual(client.post('/api/genie/login',json=credential).status_code,200)
                    self.assertEqual(owner.get('/api/genie/cart/operations/'+operation).json()['status'],'COMMITTED')
                    self.assertEqual(other.get('/api/genie/cart/operations/'+operation).json()['status'],'UNKNOWN')
                    retry=owner.post('/api/genie/cart',json=body)
                    self.assertEqual(retry.status_code,200);self.assertTrue(retry.json()['result']['data']['operation']['replayed'])
                    with sqlite3.connect(db) as sql:
                        self.assertEqual(sql.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],2)
                        self.assertEqual(sql.execute('SELECT count(*) FROM cart_edit_dispatch_v1').fetchone()[0],1)
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
