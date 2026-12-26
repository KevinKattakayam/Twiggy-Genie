"""Real PostgreSQL pilot tests. Requires an explicitly provided disposable DSN.

These tests create rows in the pilot schema. Use only an isolated synthetic DB;
they do not test the application's SQLite-backed commerce flows.
"""
from hashlib import sha256
import multiprocessing
import os
import secrets
import signal
import time
import unittest
from backend import postgres_workflow_pilot as pg

DSN=os.environ.get('TWIGGY_PG_PILOT_TEST_DSN')
W1=sha256(b'pilot-worker-one').hexdigest();W2=sha256(b'pilot-worker-two').hexdigest()

def race_reserve(dsn,owner,wid,fence,attempt,barrier,queue):
    barrier.wait(timeout=10)
    try:pg.reserve(dsn,owner,wid,W1,fence,attempt,30,20,now=1001);queue.put('ADMITTED')
    except pg.AdmissionRejected:queue.put('REJECTED')

def reserve_then_wait(dsn,owner,wid,fence,attempt,queue):
    pg.reserve(dsn,owner,wid,W1,fence,attempt,30,20,now=1001)
    queue.put('reserved')
    time.sleep(30)

@unittest.skipUnless(DSN,'Requires isolated synthetic PostgreSQL DSN')
class PostgresWorkflowPilotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):pg.migrate(DSN);pg.migrate(DSN)
    def setUp(self):
        self.owner=1000;self.wid='synthetic_'+secrets.token_urlsafe(18);self.attempt='attempt_'+secrets.token_urlsafe(18)
        pg.create(DSN,self.owner,self.wid,2000,3,100)
    def lease(self):return pg.acquire(DSN,self.owner,self.wid,W1,now=1000,seconds=10)
    def test_owner_isolation_reported_usage_and_limits(self):
        fence=self.lease();result=pg.reserve(DSN,self.owner,self.wid,W1,fence,self.attempt,40,30,now=1001)
        self.assertEqual(result['charged_tokens'],70)
        with self.assertRaises(pg.AdmissionRejected):pg.inspect(DSN,self.owner+1,self.wid)
        with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W1,fence,'other_attempt_synthetic_01',1,1,now=1002)
        pg.finish(DSN,self.owner,self.wid,W1,fence,self.attempt,(15,10),now=1002)
        self.assertEqual(pg.inspect(DSN,self.owner,self.wid)['charged_tokens'],25)
        with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W1,fence,'other_attempt_synthetic_02',80,1,now=1003)
        with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W1,fence,self.attempt,1,1,now=1003)
    def test_independent_workers_share_atomic_admission(self):
        fence=self.lease();ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=race_reserve,args=(DSN,self.owner,self.wid,fence,'attempt_'+secrets.token_urlsafe(18),barrier,queue)) for _ in range(2)]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            self.assertCountEqual([queue.get(timeout=3),queue.get(timeout=3)],['ADMITTED','REJECTED'])
            self.assertEqual(pg.inspect(DSN,self.owner,self.wid)['attempts'],1)
        finally:
            for worker in workers:
                if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()
    def test_sigkill_after_reservation_retains_charge_and_blocks_takeover_admission(self):
        fence=self.lease();ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=reserve_then_wait,args=(DSN,self.owner,self.wid,fence,self.attempt,queue));worker.start()
        try:
            self.assertEqual(queue.get(timeout=10),'reserved');worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
            next_fence=pg.acquire(DSN,self.owner,self.wid,W2,now=1011,seconds=10)
            self.assertGreater(next_fence,fence)
            with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W2,next_fence,'later_attempt_synthetic_01',1,1,now=1012)
            with self.assertRaises(pg.AdmissionRejected):pg.finish(DSN,self.owner,self.wid,W1,fence,self.attempt,(1,1),now=1012)
            pg.finish(DSN,self.owner,self.wid,W2,next_fence,self.attempt,None,now=1012)
            info=pg.inspect(DSN,self.owner,self.wid)
            self.assertTrue(info['unknown_usage']);self.assertEqual(info['charged_tokens'],50)
            with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W2,next_fence,'later_attempt_synthetic_02',1,1,now=1013)
        finally:
            if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()
    def test_cancellation_stops_new_admission_but_allows_report(self):
        fence=self.lease();pg.reserve(DSN,self.owner,self.wid,W1,fence,self.attempt,20,20,now=1001)
        pg.cancel(DSN,self.owner,self.wid)
        pg.finish(DSN,self.owner,self.wid,W1,fence,self.attempt,(10,11),now=1002)
        self.assertEqual(pg.inspect(DSN,self.owner,self.wid)['charged_tokens'],21)
        with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W1,fence,'cancelled_attempt_000001',1,1,now=1003)
    def test_stale_fence_and_injection_characters_rejected(self):
        fence=self.lease();new=pg.acquire(DSN,self.owner,self.wid,W2,now=1011,seconds=10)
        with self.assertRaises(pg.AdmissionRejected):pg.reserve(DSN,self.owner,self.wid,W1,fence,self.attempt,1,1,now=1012)
        with self.assertRaises(pg.AdmissionRejected):pg.inspect(DSN,self.owner,"synthetic'; DROP SCHEMA twiggy_workflow_pilot CASCADE;--")
        self.assertEqual(pg.inspect(DSN,self.owner,self.wid)['lease_fence'],new)
