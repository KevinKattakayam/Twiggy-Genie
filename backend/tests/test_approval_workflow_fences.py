"""Server-only approval handoff; no model-supplied worker authority."""
from hashlib import sha256
import time
import unittest
from contextlib import closing
from backend import approval_workflow_fences as fences, contract_recovery, recovery, commerce, proposals, workflow_lease, durable_provider_attempts
from backend.dev_api import connect
from backend.tests import test_proposal_outcomes_38 as fixture

class ApprovalFenceTest(unittest.TestCase):
    def setUp(self):
        fixture.ProposalOutcomeTest.setUp(self)
        self.bearer='synthetic-approval-test-token'
        with connect(self.path) as db:db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(self.bearer.encode()).hexdigest(),1))
    def tearDown(self):fixture.ProposalOutcomeTest.tearDown(self)
    def lease(self,name):
        wf='approval_synthetic_workflow_'+name;worker='approval_synthetic_worker_'+name;session='synthetic-approved-session'
        durable_provider_attempts.create(self.path,wf,1,session,None,time.time()+120,1,None)
        token=workflow_lease.acquire(self.path,wf,1,session,None,worker,seconds=120)
        return (wf,sha256(worker.encode()).hexdigest(),token),worker,session
    def test_reserved_proposal_cannot_bypass_stale_lease(self):
        token=proposals.create(self.path,1,'clear_eta')['proposals'][0]['proposal_id']
        authority,worker,session=self.lease('proposal')
        contract_recovery.reserve(self.path,1,token,self.bearer,workflow_authority=authority,workflow_session=session)
        workflow_lease.release(self.path,authority[0],1,None,worker,authority[2])
        workflow_lease.acquire(self.path,authority[0],1,session,None,'approval_new_worker_for_proposal',seconds=120)
        with self.assertRaises(commerce.Rejected):proposals.apply(self.path,1,token)
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT max_eta_minutes FROM cart_settings WHERE user_id=1').fetchone()[0],30)
            self.assertEqual(db.execute('SELECT count(*) FROM proposal_operation_outcomes_v1').fetchone()[0],0)
        self.assertEqual(proposals.recover_outcome(self.path,1,token)['status'],'UNKNOWN')
    def test_fresh_reserved_proposal_records_fence_and_commits(self):
        token=proposals.create(self.path,1,'clear_eta')['proposals'][0]['proposal_id']
        authority,_,session=self.lease('proposal_ok')
        contract_recovery.reserve(self.path,1,token,self.bearer,workflow_authority=authority,workflow_session=session)
        result=proposals.apply(self.path,1,token)
        self.assertEqual(proposals.recover_outcome(self.path,1,token)['result_cart_version'],result['cart_version'])
        with closing(connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT workflow_id,fencing_token FROM proposal_operation_outcomes_v1').fetchone(),(authority[0],authority[2]))
    def test_checkout_fence_and_already_committed_recovery(self):
        with connect(self.path) as db:db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
        commerce.update_cart(self.path,1,fixture.FIXTURE,'d4',1,'add',None,None,None,None,False)
        preview=commerce.preview(self.path,1,fixture.FIXTURE);token=preview['confirmation_id']
        authority,worker,session=self.lease('order')
        recovery.save(self.path,session,1,token,self.bearer,workflow_authority=authority)
        workflow_lease.release(self.path,authority[0],1,None,worker,authority[2])
        workflow_lease.acquire(self.path,authority[0],1,session,None,'approval_new_worker_for_order',seconds=120)
        with self.assertRaises(commerce.Rejected):commerce.place(self.path,1,fixture.FIXTURE,token)
        with closing(connect(self.path)) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_direct_mcp_approval_still_works(self):
        token=proposals.create(self.path,1,'clear_eta')['proposals'][0]['proposal_id']
        result=proposals.apply(self.path,1,token)
        self.assertGreater(result['cart_version'],0)

    def test_cross_session_and_rebinding_are_rejected(self):
        token=proposals.create(self.path,1,'clear_eta')['proposals'][0]['proposal_id']
        authority,_,session=self.lease('bound')
        with self.assertRaises(fences.FenceConflict):contract_recovery.reserve(self.path,1,token,self.bearer,workflow_authority=authority,workflow_session='different-session')
        with closing(connect(self.path)) as db:self.assertEqual(db.execute('SELECT count(*) FROM approval_workflow_fences_v1').fetchone()[0],0)
        contract_recovery.reserve(self.path,1,token,self.bearer,workflow_authority=authority,workflow_session=session)
        second,_,second_session=self.lease('other')
        with closing(connect(self.path)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(fences.FenceConflict):
                fences.bind(db,1,'proposal',sha256(token.encode()).hexdigest(),sha256(self.bearer.encode()).hexdigest(),second,second_session)
        with closing(connect(self.path)) as db:self.assertEqual(db.execute('SELECT workflow_id FROM approval_workflow_fences_v1').fetchone()[0],authority[0])
    def test_revoked_bearer_blocks_new_proposal_mutation(self):
        token=proposals.create(self.path,1,'clear_eta')['proposals'][0]['proposal_id']
        authority,_,session=self.lease('revoked')
        contract_recovery.reserve(self.path,1,token,self.bearer,workflow_authority=authority,workflow_session=session)
        with connect(self.path) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(sha256(self.bearer.encode()).hexdigest(),))
        with self.assertRaises(commerce.Rejected):proposals.apply(self.path,1,token)
    def test_committed_order_can_be_read_after_lease_released(self):
        with connect(self.path) as db:db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
        commerce.update_cart(self.path,1,fixture.FIXTURE,'d4',1,'add',None,None,None,None,False)
        preview=commerce.preview(self.path,1,fixture.FIXTURE);token=preview['confirmation_id']
        authority,worker,session=self.lease('committed')
        recovery.save(self.path,session,1,token,self.bearer,workflow_authority=authority)
        first=commerce.place(self.path,1,fixture.FIXTURE,token)
        workflow_lease.release(self.path,authority[0],1,None,worker,authority[2])
        second=commerce.place(self.path,1,fixture.FIXTURE,token)
        self.assertEqual(first['order_id'],second['order_id']);self.assertTrue(second['retry'])
        with closing(connect(self.path)) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
