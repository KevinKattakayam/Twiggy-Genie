"""Synthetic owner-scoped cancellation journal, replay and stale-worker checks."""
from hashlib import sha256
from contextlib import closing
import multiprocessing
import signal
import time
import unittest
from backend import commerce, durable_provider_attempts, workflow_lease, order_cancel_journal as journal
from backend.dev_api import connect
from backend.tests import test_proposal_outcomes_38 as fixture

WORKFLOW='synthetic_cancel_workflow_0001';WORKER='synthetic_cancel_worker_000001';SESSION='synthetic-session';BEARER='synthetic-bearer-credential'

def _cancel_then_wait(path,order,queue):
    result=journal.apply(path,1,'synthetic_cancel_operation_01',WORKFLOW,order)
    queue.put(result['state']);time.sleep(30)

class CancellationJournalTest(unittest.TestCase):
    def setUp(self):
        fixture.ProposalOutcomeTest.setUp(self)
        with connect(self.path) as db:
            db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(BEARER.encode()).hexdigest(),1))
        commerce.update_cart(self.path,1,fixture.FIXTURE,'d4',1,'add',None,None,None,None,False)
        confirmation=commerce.preview(self.path,1,fixture.FIXTURE)['confirmation_id']
        self.order=commerce.place(self.path,1,fixture.FIXTURE,confirmation)['order_id']
        durable_provider_attempts.create(self.path,WORKFLOW,1,SESSION,None,time.time()+120,1,None)
        fence=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,WORKER,seconds=120)
        self.lease=(sha256(WORKER.encode()).hexdigest(),fence)
    def tearDown(self):fixture.ProposalOutcomeTest.tearDown(self)
    def prepare(self,op='synthetic_cancel_operation_01'):
        self.assertEqual(journal.prepare(self.path,1,op,WORKFLOW,self.order,SESSION,BEARER,self.lease),'PREPARED')
        journal.dispatch(self.path,1,op)
    def test_committed_cancel_survives_actual_sigkill_and_owner_recovery(self):
        self.prepare();ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        child=ctx.Process(target=_cancel_then_wait,args=(self.path,self.order,queue));child.start()
        try:
            self.assertEqual(queue.get(timeout=10),'CANCELLED');child.kill();child.join(5);self.assertEqual(child.exitcode,-signal.SIGKILL)
            self.assertEqual(journal.reconcile(self.path,1,'synthetic_cancel_operation_01')['status'],'COMMITTED')
            self.assertEqual(journal.reconcile(self.path,2,'synthetic_cancel_operation_01')['status'],'UNKNOWN')
            self.assertEqual(journal.list_recent(self.path,2)['operations'],[])
            self.assertEqual(journal.list_recent(self.path,1)['operations'][0]['state'],'COMMITTED')
            self.assertTrue(journal.apply(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order)['operation']['replayed'])
            with closing(connect(self.path)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM order_cancellation_operations_v1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE cancelled_at IS NOT NULL').fetchone()[0],1)
        finally:
            if child.is_alive():child.terminate();child.join(5)
            queue.close()
    def test_stale_takeover_and_authoritative_noncommit(self):
        self.prepare();workflow_lease.release(self.path,WORKFLOW,1,None,WORKER,self.lease[1]);workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,'synthetic_new_cancel_worker_01',seconds=120)
        with self.assertRaises(journal.Conflict):journal.apply(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order)
        with self.assertRaises(commerce.Rejected):commerce.track(self.path,1,self.order,cancel=True)
        self.assertEqual(journal.reconcile(self.path,1,'synthetic_cancel_operation_01')['status'],'NOT_COMMITTED')
        with self.assertRaises(journal.Conflict):journal.apply(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order)
        self.assertEqual(commerce.track(self.path,1,self.order,cancel=True)['state'],'CANCELLED')
    def test_conflicting_identity_and_cross_session_denied(self):
        with self.assertRaises(journal.Conflict):journal.prepare(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order,'wrong-session',BEARER,self.lease)
        self.prepare()
        with self.assertRaises(journal.Conflict):journal.apply(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,'other-order')
