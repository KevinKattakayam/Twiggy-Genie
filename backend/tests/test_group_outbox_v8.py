"""SQLite local consumer: fencing, replay and actual killed workers."""
from hashlib import sha256
import multiprocessing
import signal
import time
import unittest
from unittest.mock import patch
from backend import collaborative_groups as groups, group_checkout, group_outbox
from backend.dev_api import connect
from backend.tests import test_group_allocation_v6 as fixture

TOKEN='synthetic-outbox-host-token'
SESSION='synthetic-outbox-host-session'


def _crash_boundary(path,queue,boundary):
    if boundary=='before_claim':
        queue.put('before_claim');time.sleep(30);return
    claim=group_outbox.claim(path,'dead-worker',now=100,lease_seconds=10)
    if boundary=='after_delivery':
        group_outbox.deliver_local(path,claim['event_id'],'dead-worker',claim['fence'],now=101)
    queue.put(claim);time.sleep(30)


def _compete(path,barrier,queue,worker):
    barrier.wait(10);queue.put(group_outbox.claim(path,worker,now=100))


class OutboxTest(unittest.TestCase):
    def setUp(self):
        fixture.GroupAllocationTest.setUp(self)
        with connect(self.db) as db:db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(TOKEN.encode()).hexdigest(),1))
        for uid in (1,2,3):
            state=groups.inspect(self.db,uid,self.gid)
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}])
        revision=groups.inspect(self.db,1,self.gid)['revision']
        p=group_checkout.preview(self.db,1,TOKEN,SESSION,self.gid,revision)
        self.order=group_checkout.approve(self.db,1,TOKEN,SESSION,self.gid,p['checkout_id'],'order')['order_id']
        with connect(self.db) as db:self.event=db.execute('SELECT event_id FROM group_order_outbox_v1').fetchone()[0]
    def tearDown(self):fixture.GroupAllocationTest.tearDown(self)

    def test_claim_delivery_ack_and_no_duplicate(self):
        self.assertEqual(group_outbox.customer_status(self.db,2,self.gid,self.order),{'status':'pending'})
        self.assertEqual(group_outbox.customer_status(self.db,999,self.gid,self.order),{'status':'unknown'})
        self.assertEqual(group_outbox.customer_status(self.db,2,'other-group',self.order),{'status':'unknown'})
        c=group_outbox.claim(self.db,'w',now=10)
        first=group_outbox.deliver_local(self.db,self.event,'w',c['fence'],now=11)
        self.assertEqual(group_outbox.customer_status(self.db,2,self.gid,self.order),{'status':'recorded'})
        second=group_outbox.deliver_local(self.db,self.event,'w',c['fence'],now=12)
        self.assertFalse(first['replayed']);self.assertTrue(second['replayed'])
        self.assertEqual(group_outbox.acknowledge(self.db,self.event,'w',c['fence'],now=13)['status'],'DONE')
        self.assertIsNone(group_outbox.claim(self.db,'other',now=20))
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_events_v1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT state FROM group_order_outbox_v1').fetchone()[0],'DONE')
            self.assertEqual(db.execute('SELECT state FROM group_outbox_delivery_v1').fetchone()[0],'DONE')

    def test_takeover_fences_stale_and_ack_requires_evidence(self):
        one=group_outbox.claim(self.db,'old',now=100,lease_seconds=10)
        with self.assertRaises(group_outbox.Conflict):group_outbox.acknowledge(self.db,self.event,'old',one['fence'],now=101)
        self.assertIsNone(group_outbox.claim(self.db,'new',now=109))
        two=group_outbox.claim(self.db,'new',now=110)
        self.assertGreater(two['fence'],one['fence'])
        with self.assertRaises(group_outbox.Conflict):group_outbox.deliver_local(self.db,self.event,'old',one['fence'],now=111)
        group_outbox.deliver_local(self.db,self.event,'new',two['fence'],now=111)
        group_outbox.acknowledge(self.db,self.event,'new',two['fence'],now=112)

    def test_changed_recovery_binding_invalidates_old_claim(self):
        def bound(epoch):
            def open_bound(*args,**kwargs):
                db=connect(*args,**kwargs);db.recovery_binding={'deployment':'synthetic','database':'synthetic','epoch':epoch};return db
            return open_bound
        with patch.object(group_outbox,'connect',bound(1)):
            first=group_outbox.claim(self.db,'old',now=100,lease_seconds=10)
        with patch.object(group_outbox,'connect',bound(2)):
            with self.assertRaises(group_outbox.Conflict):
                group_outbox.deliver_local(self.db,self.event,'old',first['fence'],now=101)
            second=group_outbox.claim(self.db,'new',now=110)
            group_outbox.deliver_local(self.db,self.event,'new',second['fence'],now=111)
            group_outbox.acknowledge(self.db,self.event,'new',second['fence'],now=112)

    def test_retry_schedule_and_explicit_dead(self):
        now=100
        for attempt in range(group_outbox.MAX_ATTEMPTS):
            c=group_outbox.claim(self.db,'w',now=now)
            self.assertEqual(c['attempt'],attempt+1)
            result=group_outbox.defer(self.db,self.event,'w',c['fence'],now=now)
            if attempt+1<group_outbox.MAX_ATTEMPTS:
                self.assertIsNone(group_outbox.claim(self.db,'w',now=result['next_attempt']-0.1))
            now=result['next_attempt']
        self.assertEqual(result['status'],'DEAD');self.assertIsNone(group_outbox.claim(self.db,'w',now=now))
        self.assertEqual(group_outbox.customer_status(self.db,2,self.gid,self.order),{'status':'intervention_required'})
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT state FROM group_order_outbox_v1').fetchone()[0],'PENDING')

    def test_independent_processes_compete_for_claim(self):
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);q=ctx.Queue()
        workers=[ctx.Process(target=_compete,args=(self.db,barrier,q,'worker-'+str(i))) for i in range(2)]
        for w in workers:w.start()
        try:
            for w in workers:w.join(15)
            self.assertTrue(all(w.exitcode==0 for w in workers))
            results=[q.get(timeout=3),q.get(timeout=3)]
            self.assertEqual(sum(value is not None for value in results),1)
        finally:
            for w in workers:
                if w.is_alive():w.kill();w.join(5)
            q.close()

    def test_actual_sigkill_boundaries_recover_without_duplicate(self):
        for boundary in ('before_claim','after_claim','after_delivery'):
            with self.subTest(boundary=boundary):
                # Restore the event to a fresh pending state for each isolated boundary.
                with connect(self.db) as db:
                    db.execute('DELETE FROM group_order_events_v1');db.execute('DELETE FROM group_outbox_delivery_v1')
                    db.execute("UPDATE group_order_outbox_v1 SET state='PENDING'")
                ctx=multiprocessing.get_context('spawn');q=ctx.Queue();p=ctx.Process(target=_crash_boundary,args=(self.db,q,boundary));p.start()
                try:
                    q.get(timeout=10);p.kill();p.join(5);self.assertEqual(p.exitcode,-signal.SIGKILL)
                    recovered=group_outbox.claim(self.db,'recovery',now=111)
                    self.assertIsNotNone(recovered)
                    outcome=group_outbox.deliver_local(self.db,self.event,'recovery',recovered['fence'],now=112)
                    self.assertEqual(outcome['replayed'],boundary=='after_delivery')
                    group_outbox.acknowledge(self.db,self.event,'recovery',recovered['fence'],now=113)
                    with connect(self.db) as db:
                        self.assertEqual(db.execute('SELECT count(*) FROM group_order_events_v1').fetchone()[0],1)
                        self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                finally:
                    if p.is_alive():p.kill();p.join(5)
                    q.close()


if __name__=='__main__':unittest.main()
