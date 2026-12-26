"""Actual official MCP transport consumes only a server-admitted fenced edit."""
import asyncio
from hashlib import sha256
import sqlite3
import time
import unittest
import httpx
from backend import cart_edit_journal, durable_provider_attempts, workflow_lease
from backend.tests import test_mcp_integration as harness

WORKFLOW='synthetic_mcp_fenced_workflow_001'
SESSION='synthetic-session-marker'
WORKER='synthetic_mcp_fenced_worker_001'
NEW_WORKER='synthetic_mcp_fenced_worker_002'

class FencedMCPTest(unittest.TestCase):
    setUpClass=classmethod(harness.MCPIntegration.setUpClass.__func__)
    tearDownClass=classmethod(harness.MCPIntegration.tearDownClass.__func__)
    token=harness.MCPIntegration.token
    client=harness.MCPIntegration.client

    def owner(self):
        token=self.token()
        uid=httpx.get(self.base+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
        return token,uid

    def workflow(self,uid):
        durable_provider_attempts.create(self.db,WORKFLOW+str(uid),uid,SESSION,None,time.time()+120,3,100)
        fence=workflow_lease.acquire(self.db,WORKFLOW+str(uid),uid,SESSION,None,WORKER)
        return (sha256(WORKER.encode()).hexdigest(),fence)

    def test_fenced_edit_and_owner_scoped_recovery_over_official_sdk(self):
        token,uid=self.owner()
        async def run():
            async with self.client(token) as client:
                added=(await client.call_tool('add_to_cart',{'dish_id':'d4','quantity':1})).structuredContent
                self.assertEqual(added['status'],'OK')
                lease=self.workflow(uid);op='synthetic_mcp_fenced_edit_001'
                cart_edit_journal.prepare(self.db,uid,op,WORKFLOW+str(uid),'d4',2,'set',1,expected_lease=lease)
                cart_edit_journal.dispatch(self.db,uid,op)
                args={'dish_id':'d4','quantity':2,'operation':'set','expected_cart_version':1,'operation_id':op,'workflow_id':WORKFLOW+str(uid)}
                result=(await client.call_tool('add_to_cart',args)).structuredContent
                self.assertEqual(result['status'],'OK');self.assertEqual(result['data']['operation']['result_quantity'],2)
                repeat=(await client.call_tool('add_to_cart',args)).structuredContent
                self.assertTrue(repeat['data']['operation']['replayed'])
                evidence=(await client.call_tool('view_cart',{'operation_id':op})).structuredContent
                self.assertEqual(evidence['data']['status'],'COMMITTED')
                settled=(await client.call_tool('view_cart',{'operation_id':op,'reconcile':True})).structuredContent
                self.assertEqual(settled['data']['status'],'COMMITTED')
            async with self.client(self.token()) as other:
                evidence=(await other.call_tool('view_cart',{'operation_id':op})).structuredContent
                self.assertEqual(evidence['data']['status'],'UNKNOWN')
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=?',(uid,)).fetchone()[0],2)
                self.assertEqual(db.execute('SELECT count(*) FROM cart_edit_dispatch_v1 WHERE user_id=?',(uid,)).fetchone()[0],1)
        asyncio.run(run())

    def test_takeover_rejects_stale_fence_and_unfenced_dispatch(self):
        token,uid=self.owner()
        async def run():
            async with self.client(token) as client:
                self.assertEqual((await client.call_tool('add_to_cart',{'dish_id':'d4'})).structuredContent['status'],'OK')
                lease=self.workflow(uid);op='synthetic_mcp_fenced_edit_002'
                cart_edit_journal.prepare(self.db,uid,op,WORKFLOW+str(uid),'d4',1,'remove',1,expected_lease=lease)
                cart_edit_journal.dispatch(self.db,uid,op)
                workflow_lease.release(self.db,WORKFLOW+str(uid),uid,None,WORKER,lease[1])
                self.assertGreater(workflow_lease.acquire(self.db,WORKFLOW+str(uid),uid,SESSION,None,NEW_WORKER),lease[1])
                args={'dish_id':'d4','quantity':1,'operation':'remove','expected_cart_version':1,'operation_id':op,'workflow_id':WORKFLOW+str(uid)}
                self.assertEqual((await client.call_tool('add_to_cart',args)).structuredContent['status'],'REJECTED')
                self.assertEqual(cart_edit_journal.reconcile(self.db,uid,op)['status'],'NOT_COMMITTED')
                plain='synthetic_mcp_unfenced_edit_01';independent='synthetic_independent_workflow'
                cart_edit_journal.prepare(self.db,uid,plain,independent,'d4',2,'set',1)
                cart_edit_journal.dispatch(self.db,uid,plain)
                args.update(operation='set',quantity=2,operation_id=plain,workflow_id=independent)
                self.assertEqual((await client.call_tool('add_to_cart',args)).structuredContent['status'],'REJECTED')
                self.assertEqual(cart_edit_journal.reconcile(self.db,uid,plain)['status'],'NOT_COMMITTED')
                self.assertEqual((await client.call_tool('add_to_cart',{'dish_id':'d4','quantity':2,'operation':'set','expected_cart_version':1})).structuredContent['status'],'OK')
        asyncio.run(run())

    def test_real_genie_dispatch_uses_fence_and_rejects_takeover(self):
        from unittest.mock import patch
        from backend import genie, workflow_context
        token,uid=self.owner();wf=WORKFLOW+str(uid)
        async def run():
            async with self.client(token) as client:
                self.assertEqual((await client.call_tool('add_to_cart',{'dish_id':'d4'})).structuredContent['status'],'OK')
                lease=self.workflow(uid)
                execution=workflow_context.Workflow.start(uid)
                execution.workflow_id=wf;execution.journal_path=self.db;execution.journal_session=SESSION
                execution.journal_started=True;execution.worker_id=WORKER;execution.lease_fence=lease[1]
                marker=workflow_context.CURRENT.set(execution)
                try:
                    with patch.object(genie,'DB',self.db):
                        result=await genie.execute_tool(client,'add_to_cart',{'dish_id':'d4','quantity':2,'operation':'set','expected_cart_version':1})
                    self.assertEqual(result['status'],'OK')
                    with sqlite3.connect(self.db) as db:
                        row=db.execute('SELECT state,worker_digest,fence FROM cart_edit_dispatch_v1 WHERE operation_id=?',(execution.last_operation_id,)).fetchone()
                    self.assertEqual((row[0],row[1],row[2]),('COMMITTED',lease[0],lease[1]))
                    class Takeover:
                        async def call_tool(inner,name,args):
                            if name=='add_to_cart':
                                workflow_lease.release(self.db,wf,uid,None,WORKER,lease[1])
                                workflow_lease.acquire(self.db,wf,uid,SESSION,None,NEW_WORKER)
                            return await client.call_tool(name,args)
                    with patch.object(genie,'DB',self.db):
                        with self.assertRaises(genie.CartUpdateUnconfirmed):
                            await genie.execute_tool(Takeover(),'add_to_cart',{'dish_id':'d4','quantity':1,'operation':'remove','expected_cart_version':2})
                    operation=execution.last_operation_id
                finally:
                    workflow_context.CURRENT.reset(marker)
                self.assertEqual(cart_edit_journal.reconcile(self.db,uid,operation)['status'],'NOT_COMMITTED')
                with sqlite3.connect(self.db) as db:
                    self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=?',(uid,)).fetchone()[0],2)
                    self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        asyncio.run(run())
