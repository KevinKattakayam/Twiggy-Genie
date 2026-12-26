"""Official MCP integration for lease-bound simulated cancellation."""
import asyncio
from hashlib import sha256
import sqlite3
import time
import unittest
import httpx
from backend import durable_provider_attempts, workflow_lease, order_cancel_journal
from backend.tests import test_mcp_integration as harness

class CancellationMCPTest(unittest.TestCase):
    setUpClass=classmethod(harness.MCPIntegration.setUpClass.__func__)
    tearDownClass=classmethod(harness.MCPIntegration.tearDownClass.__func__)
    token=harness.MCPIntegration.token
    client=harness.MCPIntegration.client
    def test_identified_cancel_and_direct_mcp_isolation(self):
        token=self.token();uid=httpx.get(self.base+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
        async def run():
            async with self.client(token) as client:
                self.assertEqual((await client.call_tool('add_to_cart',{'dish_id':'d4'})).structuredContent['status'],'OK')
                confirmation=(await client.call_tool('preview_order',{})).structuredContent['data']['confirmation_id']
                order=(await client.call_tool('place_order',{'confirmation_id':confirmation})).structuredContent['data']['order_id']
                workflow='synthetic_mcp_cancel_workflow01';worker='synthetic_mcp_cancel_worker0001';session='synthetic-cancel-session';operation='synthetic_mcp_cancel_operation01'
                durable_provider_attempts.create(self.db,workflow,uid,session,None,time.time()+120,1,None)
                fence=workflow_lease.acquire(self.db,workflow,uid,session,None,worker)
                lease=(sha256(worker.encode()).hexdigest(),fence)
                order_cancel_journal.prepare(self.db,uid,operation,workflow,order,session,token,lease)
                order_cancel_journal.dispatch(self.db,uid,operation)
                # Separate direct requests cannot bypass an unresolved admission.
                self.assertEqual((await client.call_tool('cancel_order',{'order_id':order})).structuredContent['status'],'REJECTED')
                args={'order_id':order,'operation_id':operation,'workflow_id':workflow}
                result=(await client.call_tool('cancel_order',args)).structuredContent
                self.assertEqual(result['status'],'OK');self.assertEqual(result['data']['state'],'CANCELLED')
                self.assertTrue((await client.call_tool('cancel_order',args)).structuredContent['data']['operation']['replayed'])
                self.assertEqual(order_cancel_journal.reconcile(self.db,uid,operation)['status'],'COMMITTED')
            async with self.client(self.token()) as other:
                self.assertEqual((await other.call_tool('cancel_order',args)).structuredContent['status'],'REJECTED')
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM order_cancellation_operations_v1 WHERE user_id=?',(uid,)).fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=? AND cancelled_at IS NOT NULL',(uid,)).fetchone()[0],1)
        asyncio.run(run())
