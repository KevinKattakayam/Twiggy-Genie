"""Transaction-level outcome and lease tests with independent synthetic data."""
from hashlib import sha256
from pathlib import Path
import multiprocessing
import signal
import sqlite3
import tempfile
import time
import unittest

from backend import commerce, proposals, workflow_lease, durable_provider_attempts
from backend.dev_api import connect, initialize
from backend.tests.test_commerce import FIXTURE

WORKFLOW='synthetic_proposal_workflow_01'
SESSION='synthetic-proposal-session'
OLD='synthetic_old_proposal_worker_01'
NEW='synthetic_new_proposal_worker_02'


def _commit_then_block(path, token, queue):
    result=proposals.apply(path,1,token)
    queue.put(result['cart_version'])
    time.sleep(30)


def _place_then_block(path, token, queue):
    result=commerce.place(path,1,FIXTURE,token)
    queue.put(result['order_id'])
    time.sleep(30)


class ProposalOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=str(Path(self.tmp.name)/'db.sqlite')
        initialize(self.path)
        with connect(self.path) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500)])
        commerce.setup(self.path,FIXTURE)
        commerce.update_cart(self.path,1,FIXTURE,'',1,'restrict',None,None,['peanut'],30,False)
    def tearDown(self):self.tmp.cleanup()
    def create(self):return proposals.create(self.path,1,'clear_eta')['proposals'][0]['proposal_id']
    def test_outcomes_are_owner_bound_and_never_assume_absence_is_failure(self):
        token=self.create()
        self.assertEqual(proposals.recover_outcome(self.path,1,token),{'status':'UNKNOWN'})
        result=proposals.apply(self.path,1,token)
        self.assertEqual(proposals.recover_outcome(self.path,1,token),{'status':'COMMITTED','proposal_kind':'clear_eta','result_cart_version':result['cart_version']})
        self.assertEqual(proposals.recover_outcome(self.path,2,token),{'status':'UNKNOWN'})
        with self.assertRaises(commerce.Rejected):proposals.apply(self.path,1,token)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM proposal_operation_outcomes_v1').fetchone()[0],1)
            self.assertIsNone(db.execute('SELECT max_eta_minutes FROM cart_settings WHERE user_id=1').fetchone()[0])
    def test_latest_reserved_outcome_requires_owner_and_never_replays(self):
        from backend import contract_recovery
        token=self.create();bearer='synthetic-test-bearer'
        with connect(self.path) as db:
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(bearer.encode()).hexdigest(),1))
        contract_recovery.reserve(self.path,1,token,bearer)
        self.assertEqual(proposals.recover_latest_outcome(self.path,1),{'status':'UNKNOWN'})
        result=proposals.apply(self.path,1,token)
        self.assertEqual(proposals.recover_latest_outcome(self.path,1)['result_cart_version'],result['cart_version'])
        self.assertEqual(proposals.recover_latest_outcome(self.path,2),{'status':'UNKNOWN'})

    def test_stale_worker_rejected_inside_mutation_transaction(self):
        token=self.create()
        durable_provider_attempts.create(self.path,WORKFLOW,1,SESSION,None,time.time()+60,3,100)
        old=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,OLD)
        authority=(WORKFLOW,sha256(OLD.encode()).hexdigest(),old)
        workflow_lease.release(self.path,WORKFLOW,1,None,OLD,old)
        new=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,NEW)
        self.assertGreater(new,old)
        with self.assertRaises(commerce.Rejected):proposals.apply(self.path,1,token,workflow_authority=authority)
        self.assertEqual(proposals.recover_outcome(self.path,1,token),{'status':'UNKNOWN'})
        with sqlite3.connect(self.path) as db:self.assertEqual(db.execute('SELECT max_eta_minutes FROM cart_settings WHERE user_id=1').fetchone()[0],30)
        result=proposals.apply(self.path,1,token,workflow_authority=(WORKFLOW,sha256(NEW.encode()).hexdigest(),new))
        self.assertEqual(proposals.recover_outcome(self.path,1,token)['result_cart_version'],result['cart_version'])
    def test_stale_worker_checkout_is_rejected_and_committed_retry_recovers(self):
        with connect(self.path) as db:db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
        commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        preview=commerce.preview(self.path,1,FIXTURE)
        durable_provider_attempts.create(self.path,WORKFLOW,1,SESSION,None,time.time()+60,3,100)
        old=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,OLD)
        stale=(WORKFLOW,sha256(OLD.encode()).hexdigest(),old)
        workflow_lease.release(self.path,WORKFLOW,1,None,OLD,old)
        new=workflow_lease.acquire(self.path,WORKFLOW,1,SESSION,None,NEW)
        with self.assertRaises(commerce.Rejected):commerce.place(self.path,1,FIXTURE,preview['confirmation_id'],workflow_authority=stale)
        with sqlite3.connect(self.path) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        fresh=(WORKFLOW,sha256(NEW.encode()).hexdigest(),new)
        result=commerce.place(self.path,1,FIXTURE,preview['confirmation_id'],workflow_authority=fresh)
        retry=commerce.place(self.path,1,FIXTURE,preview['confirmation_id'],workflow_authority=stale)
        self.assertEqual((retry['order_id'],retry['retry']),(result['order_id'],True))
        with self.assertRaises(commerce.Rejected):commerce.place(self.path,2,FIXTURE,preview['confirmation_id'])
        with sqlite3.connect(self.path) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)

    def test_actual_process_kill_after_order_commit(self):
        with connect(self.path) as db:db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
        commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        token=commerce.preview(self.path,1,FIXTURE)['confirmation_id']
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=_place_then_block,args=(self.path,token,queue));worker.start()
        try:
            order_id=queue.get(timeout=15);worker.kill();worker.join(5)
            self.assertEqual(worker.exitcode,-signal.SIGKILL)
            self.assertEqual(commerce.find_order_by_confirmation(self.path,1,token)['order_id'],order_id)
            self.assertIsNone(commerce.find_order_by_confirmation(self.path,2,token))
            replay=commerce.place(self.path,1,FIXTURE,token)
            self.assertEqual((replay['order_id'],replay['retry']),(order_id,True))
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM cart_items WHERE user_id=1').fetchone()[0],0)
        finally:
            if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()

    def test_actual_process_kill_after_reviewed_repair_commit(self):
        import json
        with connect(self.path) as db:db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
        commerce.update_cart(self.path,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        with connect(self.path) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['available']=False
            db.execute('UPDATE development_catalog SET restaurants=?',(commerce.canonical(catalog),))
        token=proposals.create(self.path,1,'repair',[['d1','d4']])['proposals'][0]['proposal_id']
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=_commit_then_block,args=(self.path,token,queue));worker.start()
        try:
            version=queue.get(timeout=15);worker.kill();worker.join(5)
            self.assertEqual(worker.exitcode,-signal.SIGKILL)
            outcome=proposals.recover_outcome(self.path,1,token)
            self.assertEqual((outcome['status'],outcome['proposal_kind'],outcome['result_cart_version']),('COMMITTED','repair',version))
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=1').fetchall(),[('d1',1)])
                self.assertEqual(db.execute('SELECT count(*) FROM proposal_operation_outcomes_v1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        finally:
            if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()

    def test_actual_process_kill_after_committed_proposal(self):
        token=self.create();ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=_commit_then_block,args=(self.path,token,queue));worker.start()
        try:
            version=queue.get(timeout=15);worker.kill();worker.join(5)
            self.assertEqual(worker.exitcode,-signal.SIGKILL)
            self.assertEqual(proposals.recover_outcome(self.path,1,token)['result_cart_version'],version)
            with self.assertRaises(commerce.Rejected):proposals.apply(self.path,1,token)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM proposal_operation_outcomes_v1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        finally:
            if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()
