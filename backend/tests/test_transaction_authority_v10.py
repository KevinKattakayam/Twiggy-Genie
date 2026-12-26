"""SQLite bearer-revocation linearization through transactions and MCP."""
import asyncio
from hashlib import sha256
import multiprocessing
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from backend import accounts, cart_lifecycle, commerce, proposals, recovery
from backend.dev_api import connect, initialize
from backend.tests.test_commerce import FIXTURE

TOKEN='synthetic-transaction-authority-token'
DIGEST=sha256(TOKEN.encode()).hexdigest()


def _add(path, digest, started, result):
    started.set()
    try:
        commerce.update_cart(path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,bearer_digest=digest)
        result.put('COMMITTED')
    except commerce.Rejected:
        result.put('REJECTED')


class TransactionAuthorityTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/'authority.sqlite')
        initialize(self.path)
        with connect(self.path) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500)])
        commerce.setup(self.path,FIXTURE);recovery.setup(self.path);accounts.migration(self.path)
        with connect(self.path) as db:
            db.execute('INSERT INTO accounts(user_id,username,password_hash) VALUES(1,?,?)',('synthetic-authority-user','unused'))
            db.execute('INSERT INTO tokens VALUES(?,1)',(DIGEST,))
            db.execute('INSERT INTO account_sessions VALUES(?,?)',(DIGEST,time.time()+300))

    def revoke(self):
        with connect(self.path) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(DIGEST,))

    def update(self,operation='add',quantity=1):
        return commerce.update_cart(self.path,1,FIXTURE,'d4',quantity,operation,None,None,None,None,False,bearer_digest=DIGEST)

    def test_revocation_precedes_waiting_mutation_across_processes(self):
        ctx=multiprocessing.get_context('spawn');started=ctx.Event();result=ctx.Queue()
        with connect(self.path) as lock:
            lock.execute('BEGIN IMMEDIATE')
            process=ctx.Process(target=_add,args=(self.path,DIGEST,started,result));process.start()
            try:
                self.assertTrue(started.wait(10))
                lock.execute('DELETE FROM tokens WHERE token_hash=?',(DIGEST,));lock.commit()
                process.join(15);self.assertEqual(process.exitcode,0);self.assertEqual(result.get(timeout=3),'REJECTED')
            finally:
                if process.is_alive():process.kill();process.join(5)
                result.close()
        with connect(self.path) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)

    def test_committed_mutation_precedes_revocation_but_replay_and_reads_fail(self):
        op='synthetic_authority_operation_01';workflow='synthetic_authority_workflow_01'
        cart_lifecycle.prepare(self.path,1,op,workflow,'d4',1,0,bearer_digest=DIGEST)
        cart_lifecycle.dispatch(self.path,1,op,bearer_digest=DIGEST)
        first=commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,
                                   expected_cart_version=0,operation_id=op,workflow_id=workflow,bearer_digest=DIGEST)
        self.assertEqual(first['operation']['status'],'COMMITTED');self.revoke()
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,
                                 expected_cart_version=0,operation_id=op,workflow_id=workflow,bearer_digest=DIGEST)
        with self.assertRaises(commerce.Rejected):commerce.cart_operation_status(self.path,1,op,bearer_digest=DIGEST)
        with self.assertRaises(cart_lifecycle.Conflict):cart_lifecycle.reconcile(self.path,1,op,bearer_digest=DIGEST)
        with self.assertRaises(commerce.Rejected):commerce.view(self.path,1,FIXTURE,bearer_digest=DIGEST)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],1)

    def test_revoked_or_expired_bearer_cannot_edit_preview_place_or_cancel(self):
        self.update();preview=commerce.preview(self.path,1,FIXTURE,bearer_digest=DIGEST)
        with connect(self.path) as db:db.execute('UPDATE account_sessions SET expires_at=0 WHERE token_hash=?',(DIGEST,))
        for action,qty in (('set',2),('remove',1)):
            with self.assertRaises(commerce.Rejected):self.update(action,qty)
        with self.assertRaises(commerce.Rejected):commerce.preview(self.path,1,FIXTURE,bearer_digest=DIGEST)
        with self.assertRaises(commerce.Rejected):commerce.place(self.path,1,FIXTURE,preview['confirmation_id'],bearer_digest=DIGEST)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_revoked_cannot_cancel_or_read_committed_order(self):
        self.update();preview=commerce.preview(self.path,1,FIXTURE,bearer_digest=DIGEST)
        order=commerce.place(self.path,1,FIXTURE,preview['confirmation_id'],bearer_digest=DIGEST)['order_id']
        self.revoke()
        with self.assertRaises(commerce.Rejected):commerce.track(self.path,1,order,cancel=True,bearer_digest=DIGEST)
        with self.assertRaises(commerce.Rejected):commerce.track(self.path,1,order,bearer_digest=DIGEST)
        with self.assertRaises(commerce.Rejected):commerce.find_order_by_confirmation(self.path,1,preview['confirmation_id'],bearer_digest=DIGEST)
        with connect(self.path) as db:self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(order,)).fetchone()[0])

    def test_revoked_cannot_apply_reviewed_proposal(self):
        proposal=proposals.create(self.path,1,'spice',min_spice_level=2,max_spice_level=4)['proposals'][0]['proposal_id']
        self.revoke()
        with self.assertRaises(commerce.Rejected):proposals.apply(self.path,1,proposal,bearer_digest=DIGEST)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT consumed FROM cart_proposals WHERE token_hash=?',(sha256(proposal.encode()).hexdigest(),)).fetchone()[0],0)

    def test_identified_quantity_edit_and_committed_replay_require_live_bearer(self):
        from backend import cart_edit_journal as edits
        self.update();operation='synthetic_authority_edit_01';workflow='synthetic_authority_worker_01'
        edits.prepare(self.path,1,operation,workflow,'d4',2,'set',1);edits.dispatch(self.path,1,operation)
        result=edits.apply(self.path,1,operation,workflow,'d4',2,'set',1,bearer_digest=DIGEST)
        self.assertEqual(result['operation']['status'],'COMMITTED');self.revoke()
        with self.assertRaises(edits.Conflict):edits.apply(self.path,1,operation,workflow,'d4',2,'set',1,bearer_digest=DIGEST)
        with self.assertRaises(edits.Conflict):edits.inspect(self.path,1,operation,bearer_digest=DIGEST)
        with connect(self.path) as db:self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],2)

    def test_identified_cancellation_rejects_revoked_bearer_before_commit(self):
        from backend import approval_workflow_fences,order_cancel_journal
        self.update();preview=commerce.preview(self.path,1,FIXTURE,bearer_digest=DIGEST)
        order=commerce.place(self.path,1,FIXTURE,preview['confirmation_id'],bearer_digest=DIGEST)['order_id']
        authority=approval_workflow_fences.start(self.path,1,'synthetic-session');operation='synthetic_cancel_authority_01'
        order_cancel_journal.prepare(self.path,1,operation,authority[0],order,'synthetic-session',TOKEN,(authority[1],authority[2]))
        order_cancel_journal.dispatch(self.path,1,operation);self.revoke()
        with self.assertRaises(order_cancel_journal.Conflict):order_cancel_journal.apply(self.path,1,operation,authority[0],order,bearer_digest=DIGEST)
        with connect(self.path) as db:self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(order,)).fetchone()[0])


class MCPTransactionAuthorityTest(unittest.IsolatedAsyncioTestCase):
    async def test_revocation_after_preflight_blocks_catalog_and_missing_dish_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);path=str(root/'synthetic.sqlite');gate=root/'gate';gate.mkdir()
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':path,'TWIGGY_MCP_URL':base+'/mcp',
                 'TWIGGY_TEST_AUTH_PRE_USER_BARRIER':str(gate),'TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1'}
            server=subprocess.Popen([sys.executable,'-m','uvicorn','tools.mcp_authority_barrier_v10:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                async with httpx.AsyncClient(trust_env=False,timeout=10) as http:
                    for _ in range(150):
                        if server.poll() is not None:raise RuntimeError('Synthetic server exited')
                        try:
                            if (await http.get(base+'/health')).status_code==200:break
                        except httpx.HTTPError:pass
                        await asyncio.sleep(.05)
                    else:raise RuntimeError('Synthetic server unavailable')
                    for tool,args in [('search_restaurants',{}),('get_menu',{'restaurant_id':'r1'}),('add_to_cart',{'dish_id':'not-in-catalog'})]:
                        for name in ('armed','arrived','continue'):(gate/name).unlink(missing_ok=True)
                        response=await http.post(base+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':500})
                        token=response.json()['token'];digest=sha256(token.encode()).hexdigest()
                        async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False,timeout=20) as client:
                            observed=False
                            try:
                                async with streamable_http_client(base+'/mcp',http_client=client) as (read,write,_):
                                    async with ClientSession(read,write) as session:
                                        await session.initialize();await session.list_tools();(gate/'armed').touch()
                                        task=asyncio.create_task(session.call_tool(tool,args))
                                        for _ in range(400):
                                            if (gate/'arrived').is_file():break
                                            await asyncio.sleep(.025)
                                        else:raise RuntimeError('Pre-transaction barrier unavailable')
                                        with connect(path) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(digest,))
                                        (gate/'continue').touch();outcome=await task
                                        self.assertEqual(outcome.structuredContent['status'],'REJECTED');self.assertEqual(outcome.structuredContent.get('data'),{});observed=True
                            except ExceptionGroup as error:
                                if not observed or not all(isinstance(item,httpx.HTTPStatusError) and item.response.status_code==401 for item in error.exceptions):raise
                            self.assertTrue(observed)
            finally:
                (gate/'continue').touch()
                if server.poll() is None:server.terminate();server.wait(timeout=10)

    async def test_real_mcp_revoke_after_middleware_before_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);path=str(root/'synthetic.sqlite');gate=root/'gate';gate.mkdir()
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':path,'TWIGGY_MCP_URL':base+'/mcp',
                 'TWIGGY_TEST_AUTH_BARRIER':str(gate),'TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1'}
            server=subprocess.Popen([sys.executable,'-m','uvicorn','tools.mcp_authority_barrier_v10:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                async with httpx.AsyncClient(trust_env=False,timeout=10) as http:
                    for _ in range(150):
                        if server.poll() is not None:raise RuntimeError('Synthetic server exited')
                        try:
                            if (await http.get(base+'/health')).status_code==200:break
                        except httpx.HTTPError:pass
                        await asyncio.sleep(.05)
                    else:raise RuntimeError('Synthetic server unavailable')
                    response=await http.post(base+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':500})
                    self.assertIn(response.status_code,(200,201));token=response.json()['token'];digest=sha256(token.encode()).hexdigest()
                    (gate/'armed').touch()
                    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False,timeout=20) as client:
                        observed=False
                        try:
                            async with streamable_http_client(base+'/mcp',http_client=client) as (read,write,_):
                                async with ClientSession(read,write) as session:
                                    await session.initialize();await session.list_tools()
                                    task=asyncio.create_task(session.call_tool('add_to_cart',{'dish_id':'d4','quantity':1}))
                                    for _ in range(400):
                                        if (gate/'arrived').is_file():break
                                        await asyncio.sleep(.025)
                                    else:raise RuntimeError('Mutation barrier unavailable')
                                    with connect(path) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(digest,))
                                    (gate/'continue').touch();outcome=await task
                                    self.assertEqual(outcome.structuredContent['status'],'REJECTED');observed=True
                        except ExceptionGroup as error:
                            # The SDK may send a final transport request after
                            # revocation; its 401 is expected only after the
                            # mutation's explicit rejection was observed.
                            if not observed or not all(isinstance(item,httpx.HTTPStatusError) and item.response.status_code==401 for item in error.exceptions):raise
                        self.assertTrue(observed)
                    with connect(path) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
            finally:
                (gate/'continue').touch()
                if server.poll() is None:server.terminate();server.wait(timeout=10)
