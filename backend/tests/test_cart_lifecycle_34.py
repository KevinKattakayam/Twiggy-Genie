"""Synthetic SQLite dispatch, fencing, recovery and outbox invariants."""
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from backend import cart_lifecycle,cart_outbox,commerce
from backend.dev_api import connect
from backend.tests.test_cart_operation_33 import CartOperationTest


class LifecycleTest(CartOperationTest):
    op='operation_test_000001'; wf='workflow_test_0000001'
    def prepare(self):return cart_lifecycle.prepare(self.db,1,self.op,self.wf,'d4',1,0)
    def dispatch(self):return cart_lifecycle.dispatch(self.db,1,self.op)

    def test_pending_survives_reopen_fences_owner_and_allows_other(self):
        self.assertEqual(self.prepare(),'PREPARED');self.dispatch()
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=1').fetchone()[0],'DISPATCH_PENDING')
        with self.assertRaises(commerce.Rejected):self.add(operation_id='different_operation_001')
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'],[])
        self.assertEqual(self.add(uid=2)['operation']['status'],'COMMITTED')
        self.assertEqual(cart_lifecycle.reconcile(self.db,2,self.op)['status'],'UNKNOWN')
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,self.op)['status'],'NOT_COMMITTED')
        with self.assertRaises(commerce.Rejected):self.add()
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'],[])
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,self.op)['status'],'NOT_COMMITTED')

    def test_committed_unacknowledged_fence_survives_reopen(self):
        self.prepare();self.dispatch();self.add()
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=1').fetchone()[0],'COMMITTED_PENDING_ACK')
        with self.assertRaises(commerce.Rejected):self.add(operation_id='different_operation_001',version=1)
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'][0]['quantity'],1)
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,self.op)['status'],'COMMITTED')
        self.assertEqual(self.add(operation_id='different_operation_001',version=1)['operation']['status'],'COMMITTED')

    def test_commit_reconciles_and_retry_has_one_event(self):
        self.prepare();self.dispatch();self.add()
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,self.op)['status'],'COMMITTED')
        self.assertTrue(self.add()['operation']['replayed'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=1').fetchone()[0],'COMMITTED')
            self.assertEqual(db.execute('SELECT count(*) FROM cart_outbox_v1 WHERE user_id=1').fetchone()[0],1)

    def test_pending_discovery_is_owner_scoped_and_does_not_resolve(self):
        self.prepare();self.dispatch();self.add()
        self.assertEqual(cart_lifecycle.list_pending(self.db,1),{'operations':[{
            'operation_id':self.op,'state':'COMMITTED_PENDING_ACK'}],'has_more':False})
        self.assertEqual(cart_lifecycle.list_pending(self.db,2),{'operations':[],'has_more':False})
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=1').fetchone()[0],'COMMITTED_PENDING_ACK')
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,self.op)['status'],'COMMITTED')
        self.assertEqual(cart_lifecycle.list_pending(self.db,1)['operations'],[])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=1').fetchone()[0],1)

    def test_reconcile_vs_writer_serializes_no_duplicate(self):
        self.prepare();self.dispatch();barrier=threading.Barrier(2,timeout=5)
        def write():
            barrier.wait()
            try:self.add();return 'COMMITTED'
            except commerce.Rejected:return 'REJECTED'
        def recover():barrier.wait();return cart_lifecycle.reconcile(self.db,1,self.op)['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            left=pool.submit(write);right=pool.submit(recover);out=(left.result(),right.result())
        self.assertIn(out,(('COMMITTED','COMMITTED'),('REJECTED','NOT_COMMITTED')))
        with connect(self.db) as db:
            expected=1 if out[0]=='COMMITTED' else 0
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=1').fetchone()[0],expected)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_outbox_v1 WHERE user_id=1').fetchone()[0],expected)

    def test_reconcile_vs_writer_separate_processes(self):
        import os,subprocess,sys,time
        from pathlib import Path
        self.prepare();self.dispatch();root=Path(self.tmp.name);gate=root/'start'
        script='''
import json,sys,time
from pathlib import Path
from backend import cart_lifecycle,commerce
path,role,root=sys.argv[1:];root=Path(root);(root/(role+"-ready")).touch()
deadline=time.monotonic()+10
while not (root/"start").exists():
 if time.monotonic()>deadline:raise SystemExit("gate timeout")
 time.sleep(.01)
if role=="writer":
 try:
  commerce.update_cart(path,1,[],"d4",1,"add",None,None,None,None,False,expected_cart_version=0,operation_id="operation_test_000001",workflow_id="workflow_test_0000001")
  result="COMMITTED"
 except commerce.Rejected:result="REJECTED"
else:result=cart_lifecycle.reconcile(path,1,"operation_test_000001")["status"]
print(json.dumps({"result":result}))
'''
        env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
        workers=[subprocess.Popen([sys.executable,'-c',script,self.db,role,str(root)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                 for role in ('writer','reconciler')]
        try:
            deadline=time.monotonic()+10
            while not all((root/(role+'-ready')).exists() for role in ('writer','reconciler')) and time.monotonic()<deadline:
                if any(worker.poll() is not None for worker in workers):self.fail('Worker exited before synchronization')
                time.sleep(.01)
            self.assertTrue(all((root/(role+'-ready')).exists() for role in ('writer','reconciler')))
            gate.touch();out=[]
            for worker in workers:
                stdout,stderr=worker.communicate(timeout=15);self.assertEqual(worker.returncode,0,stderr)
                import json
                out.append(json.loads(stdout)['result'])
            self.assertIn(tuple(out),(('COMMITTED','COMMITTED'),('REJECTED','NOT_COMMITTED')))
            with connect(self.db) as db:
                expected=int(out[0]=='COMMITTED')
                self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=1').fetchone()[0],expected)
                self.assertEqual(db.execute('SELECT count(*) FROM cart_outbox_v1 WHERE user_id=1').fetchone()[0],expected)
        finally:
            for worker in workers:
                if worker.poll() is None:worker.kill();worker.wait(timeout=5)

    def test_outbox_rollback_expired_lease_retry_and_duplicate_completion(self):
        from backend import cart_outbox as outbox
        with patch.object(outbox,'enqueue',side_effect=sqlite3.OperationalError('synthetic')):
            with self.assertRaises(sqlite3.OperationalError):self.add()
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'],[])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_outbox_v1').fetchone()[0],0)
        self.add();self.add()
        first=outbox.claim(self.db,now=100,lease_seconds=2);self.assertIsNotNone(first)
        self.assertIsNone(outbox.claim(self.db,now=101,lease_seconds=2))
        second=outbox.claim(self.db,now=102,lease_seconds=2);self.assertEqual(first['event_id'],second['event_id'])
        self.assertFalse(outbox.complete(self.db,first['event_id'],first['lease_token'],now=102))
        self.assertTrue(outbox.fail(self.db,second['event_id'],second['lease_token'],retryable=True,now=102))
        third=outbox.claim(self.db,now=103,lease_seconds=2)
        self.assertTrue(outbox.complete(self.db,third['event_id'],third['lease_token'],now=103))
        self.assertFalse(outbox.complete(self.db,third['event_id'],third['lease_token'],now=103))
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state,attempts FROM cart_outbox_v1').fetchone(),('DONE',3))
            self.assertEqual(db.execute('SELECT count(*) FROM cart_event_projection_v1').fetchone()[0],1)

    def test_interrupted_worker_lease_recovers_in_new_process(self):
        import subprocess,sys,os
        self.add();first=cart_outbox.claim(self.db,now=100,lease_seconds=1)
        run=subprocess.run([sys.executable,'-m','tools.run_cart_outbox','--database',self.db,'--max-events','1'],
            check=True,capture_output=True,text=True,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
        self.assertIn('completed: 1',run.stdout)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state,attempts FROM cart_outbox_v1').fetchone(),('DONE',2))
            self.assertEqual(db.execute('SELECT count(*) FROM cart_event_projection_v1').fetchone()[0],1)
        self.assertFalse(cart_outbox.complete(self.db,first['event_id'],first['lease_token'],now=102))

    def test_killed_worker_lease_recovered_by_new_process(self):
        import os,subprocess,sys,time
        from pathlib import Path
        self.add();marker=Path(self.tmp.name)/'claimed'
        env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
        worker=subprocess.Popen([sys.executable,'-m','tools.stalled_outbox_worker_35','--database',self.db,
                                  '--marker',str(marker)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            deadline=time.monotonic()+5
            while not marker.exists() and time.monotonic()<deadline:
                if worker.poll() is not None:self.fail('Worker exited before claim')
                time.sleep(.02)
            self.assertTrue(marker.exists());worker.kill();worker.wait(timeout=5)
            time.sleep(1.05)
            subprocess.run([sys.executable,'-m','tools.run_cart_outbox','--database',self.db,'--max-events','1'],
                           check=True,capture_output=True,env=env)
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT state,attempts FROM cart_outbox_v1').fetchone(),('DONE',2))
                self.assertEqual(db.execute('SELECT count(*) FROM cart_event_projection_v1').fetchone()[0],1)
        finally:
            if worker.poll() is None:worker.kill();worker.wait(timeout=5)

    def test_terminal_failure_and_expired_final_lease(self):
        self.add();one=cart_outbox.claim(self.db,now=10,lease_seconds=1)
        self.assertTrue(cart_outbox.fail(self.db,one['event_id'],one['lease_token'],retryable=False,now=10))
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT state FROM cart_outbox_v1').fetchone()[0],'DEAD')
        self.add(uid=2)
        for now in (20,22,24):self.assertIsNotNone(cart_outbox.claim(self.db,now=now,lease_seconds=1))
        self.assertIsNone(cart_outbox.claim(self.db,now=26,lease_seconds=1))
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT state FROM cart_outbox_v1 WHERE user_id=2').fetchone()[0],'DEAD')
