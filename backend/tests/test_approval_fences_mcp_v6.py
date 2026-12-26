"""Official MCP dispatch honors server-owned approval fences."""
import asyncio
from hashlib import sha256
import sqlite3
import time
import unittest
import httpx
from backend import commerce, proposals, contract_recovery, recovery, durable_provider_attempts, workflow_lease
from backend.tests import test_mcp_integration as harness

class ApprovalFenceMCPTest(unittest.TestCase):
    setUpClass=classmethod(harness.MCPIntegration.setUpClass.__func__)
    tearDownClass=classmethod(harness.MCPIntegration.tearDownClass.__func__)
    token=harness.MCPIntegration.token
    client=harness.MCPIntegration.client
    def identity(self):
        bearer=self.token();uid=httpx.get(self.base+'/api/profile',headers={'Authorization':'Bearer '+bearer}).json()['id']
        return bearer,uid
    def lease(self,uid,kind):
        wf='synthetic_approval_workflow_'+kind+str(uid);worker='synthetic_approval_worker_'+kind+str(uid);session='synthetic-approval-session'
        durable_provider_attempts.create(self.db,wf,uid,session,None,time.time()+120,1,None)
        fence=workflow_lease.acquire(self.db,wf,uid,session,None,worker,seconds=120)
        return (wf,sha256(worker.encode()).hexdigest(),fence),worker,session
    def test_stale_proposal_fence_rejected_by_actual_mcp_dispatch(self):
        bearer,uid=self.identity()
        commerce.update_cart(self.db,uid,[],'',1,'restrict',None,None,None,30,False)
        proposal=proposals.create(self.db,uid,'clear_eta')['proposals'][0]['proposal_id']
        authority,worker,session=self.lease(uid,'proposal')
        contract_recovery.reserve(self.db,uid,proposal,bearer,workflow_authority=authority,workflow_session=session)
        workflow_lease.release(self.db,authority[0],uid,None,worker,authority[2])
        workflow_lease.acquire(self.db,authority[0],uid,session,None,'synthetic_new_approval_worker',seconds=120)
        async def run():
            async with self.client(bearer) as mcp:
                result=(await mcp.call_tool('add_to_cart',{'dish_id':'','proposal_id':proposal})).structuredContent
                self.assertEqual(result['status'],'REJECTED')
        asyncio.run(run())
        self.assertEqual(proposals.recover_outcome(self.db,uid,proposal)['status'],'UNKNOWN')
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT max_eta_minutes FROM cart_settings WHERE user_id=?',(uid,)).fetchone()[0],30)
    def test_checkout_commits_once_and_recovers_after_lease_release(self):
        bearer,uid=self.identity()
        async def run():
            async with self.client(bearer) as mcp:
                self.assertEqual((await mcp.call_tool('add_to_cart',{'dish_id':'d4'})).structuredContent['status'],'OK')
                preview=(await mcp.call_tool('preview_order',{})).structuredContent
                self.assertEqual(preview['status'],'OK');confirmation=preview['data']['confirmation_id']
                authority,worker,session=self.lease(uid,'order')
                recovery.save(self.db,session,uid,confirmation,bearer,workflow_authority=authority)
                first=(await mcp.call_tool('place_order',{'confirmation_id':confirmation})).structuredContent
                self.assertEqual(first['status'],'OK')
                workflow_lease.release(self.db,authority[0],uid,None,worker,authority[2])
                retry=(await mcp.call_tool('place_order',{'confirmation_id':confirmation})).structuredContent
                self.assertEqual(retry['status'],'OK');self.assertEqual(first['data']['order_id'],retry['data']['order_id'])
                self.assertTrue(retry['data']['retry'])
            with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0],1)
        asyncio.run(run())
