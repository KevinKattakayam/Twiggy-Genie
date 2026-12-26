"""Synthetic SQLite lease and authoritative cart-boundary checks."""
from hashlib import sha256
from pathlib import Path
import multiprocessing
import signal
import sqlite3
import tempfile
import time
import unittest

from backend import accounts, cart_lifecycle, commerce, durable_provider_attempts as journal, workflow_lease, recovery
from backend.dev_api import connect, initialize
from backend.tests.test_commerce import FIXTURE

WORKFLOW='synthetic_workflow_lease_001'
OPERATION='synthetic_operation_lease_001'
WORKER='synthetic_old_worker_0001'
NEW_WORKER='synthetic_new_worker_0002'
SESSION='synthetic-session'


def _lease_worker(path,ready):
    fence=workflow_lease.acquire(path,WORKFLOW,1,SESSION,None,WORKER,seconds=1)
    lease=(sha256(WORKER.encode()).hexdigest(),fence)
    cart_lifecycle.prepare(path,1,OPERATION,WORKFLOW,'d4',1,0,expected_lease=lease)
    cart_lifecycle.dispatch(path,1,OPERATION)
    ready.put(fence)
    time.sleep(30)


def _contend(path,barrier,queue,worker):
    barrier.wait()
    try:queue.put(('acquired',workflow_lease.acquire(path,WORKFLOW,1,SESSION,None,worker)))
    except workflow_lease.LeaseConflict:queue.put(('rejected',None))


class WorkflowLeaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=str(Path(self.tmp.name)/'db.sqlite')
        initialize(self.path)
        with connect(self.path) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,?,?,?,?)',('veg','["peanut"]','Pune',500))
        commerce.setup(self.path,FIXTURE);recovery.setup(self.path);accounts.migration(self.path)
        journal.create(self.path,WORKFLOW,1,SESSION,None,time.time()+60,3,100)

    def tearDown(self):self.tmp.cleanup()

    def test_migration_is_idempotent(self):
        accounts.migration(self.path)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM schema_migrations WHERE name='015_workflow_leases.sql'").fetchone()[0],1)

    def test_wrong_recovery_epoch_cannot_acquire_or_use_lease(self):
        fence=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,WORKER)
        with sqlite3.connect(self.path) as db:db.execute('UPDATE provider_workflows_v1 SET recovery_epoch=7 WHERE workflow_id=?',(WORKFLOW,))
        with self.assertRaises(workflow_lease.LeaseConflict):
            workflow_lease.renew(self.path,WORKFLOW,1,None,WORKER,fence)
        with self.assertRaises(journal.AdmissionError):
            journal.reserve(self.path,WORKFLOW,1,SESSION,None,'groq','model',1,1,lease=(sha256(WORKER.encode()).hexdigest(),fence))

    def test_cancel_after_prepare_rejects_uncommitted_write(self):
        fence=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,WORKER)
        lease=(sha256(WORKER.encode()).hexdigest(),fence)
        cart_lifecycle.prepare(self.path,1,OPERATION,WORKFLOW,'d4',1,0,expected_lease=lease)
        cart_lifecycle.dispatch(self.path,1,OPERATION)
        journal.cancel(self.path,WORKFLOW,1)
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,expected_cart_version=0,operation_id=OPERATION,workflow_id=WORKFLOW)
        self.assertEqual(cart_lifecycle.reconcile(self.path,1,OPERATION)['status'],'NOT_COMMITTED')
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)

    def test_unknown_provider_reservation_blocks_new_lease_dispatch(self):
        fence=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,WORKER)
        old=(sha256(WORKER.encode()).hexdigest(),fence)
        attempt=journal.reserve(self.path,WORKFLOW,1,SESSION,None,'groq','model',1,1,lease=old)
        workflow_lease.release(self.path,WORKFLOW,1,None,WORKER,fence)
        new=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,NEW_WORKER)
        with self.assertRaises(journal.AdmissionError):
            journal.transition(self.path,WORKFLOW,1,SESSION,None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED',lease=old)
        with self.assertRaises(journal.AdmissionError):
            journal.reserve(self.path,WORKFLOW,1,SESSION,None,'groq','model',1,1,lease=(sha256(NEW_WORKER.encode()).hexdigest(),new))

    def test_unknown_tool_outcome_fences_stale_observation_and_new_admission(self):
        fence=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,WORKER)
        old=(sha256(WORKER.encode()).hexdigest(),fence)
        invocation=journal.admit_tool(self.path,WORKFLOW,1,SESSION,None,'add_to_cart',5,lease=old)
        workflow_lease.release(self.path,WORKFLOW,1,None,WORKER,fence)
        new=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,NEW_WORKER)
        with self.assertRaises(journal.AdmissionError):
            journal.observe_tool(self.path,WORKFLOW,1,SESSION,None,invocation,'OK',lease=old)
        with self.assertRaises(journal.AdmissionError):
            journal.admit_tool(self.path,WORKFLOW,1,SESSION,None,'view_cart',5,lease=(sha256(NEW_WORKER.encode()).hexdigest(),new))

    def test_competing_processes_one_lease_and_cross_owner_denial(self):
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=_contend,args=(self.path,barrier,queue,w)) for w in (WORKER,NEW_WORKER)]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            self.assertEqual(sorted(queue.get(timeout=3)[0] for _ in workers),['acquired','rejected'])
            with self.assertRaises(workflow_lease.LeaseConflict):
                workflow_lease.acquire(self.path,WORKFLOW,2,SESSION,None,'another_worker_id_123')
        finally:
            for worker in workers:
                if worker.is_alive():worker.terminate();worker.join(3)

    def test_killed_worker_takeover_fences_cart_at_transaction_boundary(self):
        ctx=multiprocessing.get_context('spawn');ready=ctx.Queue();worker=ctx.Process(target=_lease_worker,args=(self.path,ready));worker.start()
        try:
            self.assertEqual(ready.get(timeout=10),1)
            worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
            time.sleep(1.1)  # Actual lease expiration, not a mocked clock.
            new=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,NEW_WORKER,seconds=10)
            self.assertEqual(new,2)
            with self.assertRaises(workflow_lease.LeaseConflict):
                workflow_lease.renew(self.path,WORKFLOW,1,None,WORKER,1)
            with self.assertRaises(journal.AdmissionError):
                journal.reserve(self.path,WORKFLOW,1,SESSION,None,'groq','model',1,1,lease=(sha256(WORKER.encode()).hexdigest(),1))
            with self.assertRaises(commerce.Rejected):
                commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,expected_cart_version=0,operation_id=OPERATION,workflow_id=WORKFLOW)
            self.assertEqual(cart_lifecycle.reconcile(self.path,1,OPERATION)['status'],'NOT_COMMITTED')
            lease=(sha256(NEW_WORKER.encode()).hexdigest(),new);fresh='synthetic_operation_fresh_01'
            cart_lifecycle.prepare(self.path,1,fresh,WORKFLOW,'d4',1,0,expected_lease=lease)
            cart_lifecycle.dispatch(self.path,1,fresh)
            result=commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,expected_cart_version=0,operation_id=fresh,workflow_id=WORKFLOW)
            self.assertFalse(result['operation']['replayed'])
            journal.cancel(self.path,WORKFLOW,1)
            retry=commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False,expected_cart_version=0,operation_id=fresh,workflow_id=WORKFLOW)
            self.assertTrue(retry['operation']['replayed'])
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        finally:
            if worker.is_alive():worker.terminate();worker.join(3)
