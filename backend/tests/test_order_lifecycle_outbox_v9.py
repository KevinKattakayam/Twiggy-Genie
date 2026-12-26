"""Synthetic local order events, transaction rollback and real worker death."""
import multiprocessing
import signal
import sqlite3
import time
import unittest
from backend import commerce, order_lifecycle_outbox as outbox
from backend.dev_api import connect
from backend.tests import test_commerce as fixture
from backend.tests import test_group_checkout_v7 as group_fixture
from backend.tests import test_order_cancel_journal_v7 as cancel_fixture


def killed_worker(path,queue,boundary):
    if boundary=='before_claim':queue.put('ready');time.sleep(30);return
    claim=outbox.claim(path,'old-worker',now=100,lease_seconds=10)
    if boundary=='after_delivery':outbox.deliver_local(path,claim['event_id'],'old-worker',claim['fence'],now=101)
    queue.put(claim);time.sleep(30)


def competing_claim(path,barrier,queue,worker):
    barrier.wait(10);queue.put(outbox.claim(path,worker,now=100))


class OrderLifecycleOutboxTest(unittest.TestCase):
    def setUp(self):
        fixture.CommerceTest.setUp(self)
        self.update(dish='d4')
        self.order=self.place(self.preview()['confirmation_id'])['order_id']

    def tearDown(self):fixture.CommerceTest.tearDown(self)
    update=fixture.CommerceTest.update
    sync_catalog=fixture.CommerceTest.sync_catalog
    preview=fixture.CommerceTest.preview
    place=fixture.CommerceTest.place

    def test_transactional_placement_cancel_and_ordered_local_projection(self):
        self.assertEqual(commerce.track(self.db,1,self.order,now=1002)['local_event_delivery'],'pending')
        self.assertEqual(outbox.customer_status(self.db,2,self.order),{'status':'unknown'})
        self.assertEqual(commerce.track(self.db,1,self.order,now=1002,cancel=True)['state'],'CANCELLED')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT sequence,kind,state FROM order_lifecycle_outbox_v1 ORDER BY sequence').fetchall(),[(1,'PLACED','PENDING'),(2,'CANCELLED','PENDING')])
        one=outbox.claim(self.db,'w',now=1010)
        self.assertEqual(outbox.deliver_local(self.db,one['event_id'],'w',one['fence'],now=1011)['sequence'],1)
        # A cancellation already committed before late placement delivery must
        # never transiently regress the local projection to active.
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT state FROM order_lifecycle_projection_v1').fetchone()[0],'CANCELLED')
        self.assertIsNone(outbox.claim(self.db,'other',now=1011))
        outbox.acknowledge(self.db,one['event_id'],'w',one['fence'],now=1012)
        two=outbox.claim(self.db,'w',now=1013)
        self.assertEqual(outbox.deliver_local(self.db,two['event_id'],'w',two['fence'],now=1014)['sequence'],2)
        outbox.acknowledge(self.db,two['event_id'],'w',two['fence'],now=1015)
        self.assertEqual(commerce.track(self.db,1,self.order,now=1016)['local_event_delivery'],'recorded')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT last_sequence,state FROM order_lifecycle_projection_v1').fetchone(),(2,'CANCELLED'))
            self.assertEqual(db.execute('SELECT count(*) FROM order_lifecycle_events_v1').fetchone()[0],2)
            db.execute('DELETE FROM order_lifecycle_events_v1 WHERE sequence=2')
        self.assertEqual(outbox.customer_status(self.db,1,self.order),{'status':'unknown'})

    def test_placement_and_cancellation_rollback_if_event_insert_fails(self):
        with connect(self.db) as db:
            db.execute("CREATE TRIGGER synthetic_event_failure BEFORE INSERT ON order_lifecycle_outbox_v1 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):commerce.track(self.db,1,self.order,now=1002,cancel=True)
        with connect(self.db) as db:
            self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.order,)).fetchone()[0])
            db.execute('DROP TRIGGER synthetic_event_failure')
        self.update(dish='d4');token=self.preview(now=1003)['confirmation_id']
        with connect(self.db) as db:db.execute("CREATE TRIGGER synthetic_event_failure BEFORE INSERT ON order_lifecycle_outbox_v1 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.place(token,now=1004)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(__import__('hashlib').sha256(token.encode()).hexdigest(),)).fetchone()[0],0)

    def test_cancel_between_projection_and_ack_never_regresses_terminal_state(self):
        claim=outbox.claim(self.db,'w',now=10)
        outbox.deliver_local(self.db,claim['event_id'],'w',claim['fence'],now=11)
        commerce.track(self.db,1,self.order,now=1002,cancel=True)
        with self.assertRaises(outbox.Conflict):outbox.acknowledge(self.db,claim['event_id'],'w',claim['fence'],now=12)
        self.assertTrue(outbox.deliver_local(self.db,claim['event_id'],'w',claim['fence'],now=13)['replayed'])
        outbox.acknowledge(self.db,claim['event_id'],'w',claim['fence'],now=14)
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT state FROM order_lifecycle_projection_v1').fetchone()[0],'CANCELLED')

    def test_recovery_binding_change_fences_old_claim(self):
        from unittest.mock import patch
        with patch.object(outbox,'_binding',return_value='epoch-one'):
            claim=outbox.claim(self.db,'old',now=10)
        with patch.object(outbox,'_binding',return_value='epoch-two'):
            with self.assertRaises(outbox.Conflict):outbox.deliver_local(self.db,claim['event_id'],'old',claim['fence'],now=11)
            takeover=outbox.claim(self.db,'new',now=41)
            self.assertGreater(takeover['fence'],claim['fence'])
            outbox.deliver_local(self.db,takeover['event_id'],'new',takeover['fence'],now=42)

    def test_actual_sigkill_before_claim_after_claim_and_after_delivery(self):
        for boundary in ('before_claim','after_claim','after_delivery'):
            with self.subTest(boundary=boundary):
                with connect(self.db) as db:
                    db.execute('DELETE FROM order_lifecycle_events_v1');db.execute('DELETE FROM order_lifecycle_projection_v1')
                    db.execute("UPDATE order_lifecycle_outbox_v1 SET state='PENDING',worker=NULL,fence=0,lease_until=NULL,attempts=0")
                ctx=multiprocessing.get_context('spawn');queue=ctx.Queue();worker=ctx.Process(target=killed_worker,args=(self.db,queue,boundary));worker.start()
                try:
                    queue.get(timeout=10);worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
                    claim=outbox.claim(self.db,'recovery',now=111);self.assertIsNotNone(claim)
                    result=outbox.deliver_local(self.db,claim['event_id'],'recovery',claim['fence'],now=112)
                    self.assertEqual(result['replayed'],boundary=='after_delivery')
                    outbox.acknowledge(self.db,claim['event_id'],'recovery',claim['fence'],now=113)
                    with connect(self.db) as db:
                        self.assertEqual(db.execute('SELECT count(*) FROM order_lifecycle_events_v1').fetchone()[0],1)
                        self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                finally:
                    if worker.is_alive():worker.kill();worker.join(5)
                    queue.close()

    def test_independent_claim_race_fencing_and_intervention(self):
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=competing_claim,args=(self.db,barrier,queue,'worker-'+str(i))) for i in range(2)]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            results=[queue.get(timeout=3),queue.get(timeout=3)]
            first=next(x for x in results if x);self.assertEqual(sum(x is not None for x in results),1)
            takeover=outbox.claim(self.db,'new',now=131)
            with self.assertRaises(outbox.Conflict):outbox.deliver_local(self.db,first['event_id'],first['worker'],first['fence'],now=132)
            result=outbox.defer(self.db,takeover['event_id'],'new',takeover['fence'],now=132)
            while result['status']=='RETRY':
                now=result['next_attempt'];claim=outbox.claim(self.db,'new',now=now)
                result=outbox.defer(self.db,claim['event_id'],'new',claim['fence'],now=now)
            self.assertEqual(outbox.customer_status(self.db,1,self.order),{'status':'intervention_required'})
            commerce.track(self.db,1,self.order,now=1002,cancel=True)
            summary=outbox.diagnostics(self.db)
            self.assertEqual(summary['states']['DEAD'],1)
            self.assertEqual(summary['blocked_by_prior_event'],1)
            self.assertNotIn(self.order,str(summary))
        finally:
            for worker in workers:
                if worker.is_alive():worker.kill();worker.join(5)
            queue.close()

    def test_identified_cancellation_emits_once(self):
        c=cancel_fixture.CancellationJournalTest('test_stale_takeover_and_authoritative_noncommit');c.setUp()
        try:
            c.prepare();cancel_fixture.journal.apply(c.path,1,'synthetic_cancel_operation_01',cancel_fixture.WORKFLOW,c.order)
            cancel_fixture.journal.apply(c.path,1,'synthetic_cancel_operation_01',cancel_fixture.WORKFLOW,c.order)
            with connect(c.path) as db:
                self.assertEqual(db.execute('SELECT sequence,kind FROM order_lifecycle_outbox_v1 WHERE order_id=? ORDER BY sequence',(c.order,)).fetchall(),[(1,'PLACED'),(2,'CANCELLED')])
        finally:c.tearDown()

    def test_cancel_delivery_sigkill_for_ordinary_and_group_orders(self):
        g=group_fixture.GroupCheckoutTest('test_two_previews_only_one_can_commit_and_new_session_can_recover');g.setUp()
        try:
            g.selections();preview=g.preview();group_order=group_fixture.group_checkout.approve(g.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,g.gid,preview['checkout_id'],'order')['order_id']
            commerce.track(g.db,1,group_order,cancel=True)
            commerce.track(self.db,1,self.order,now=1002,cancel=True)
            for path in (self.db,g.db):
                with self.subTest(path='group' if path==g.db else 'ordinary'):
                    first=outbox.claim(path,'first',now=80);outbox.deliver_local(path,first['event_id'],'first',first['fence'],now=81);outbox.acknowledge(path,first['event_id'],'first',first['fence'],now=82)
                    ctx=multiprocessing.get_context('spawn');queue=ctx.Queue();worker=ctx.Process(target=killed_worker,args=(path,queue,'after_delivery'));worker.start()
                    try:
                        event=queue.get(timeout=10);worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
                        takeover=outbox.claim(path,'recovery',now=111)
                        self.assertEqual(event['event_id'],takeover['event_id'])
                        self.assertTrue(outbox.deliver_local(path,takeover['event_id'],'recovery',takeover['fence'],now=112)['replayed'])
                        outbox.acknowledge(path,takeover['event_id'],'recovery',takeover['fence'],now=113)
                        with connect(path) as db:
                            self.assertEqual(db.execute('SELECT count(*) FROM order_lifecycle_events_v1 WHERE kind="CANCELLED"').fetchone()[0],1)
                            self.assertEqual(db.execute('SELECT state FROM order_lifecycle_projection_v1').fetchone()[0],'CANCELLED')
                    finally:
                        if worker.is_alive():worker.kill();worker.join(5)
                        queue.close()
        finally:g.tearDown()

    def test_group_order_preserves_legacy_event_and_has_lifecycle_events(self):
        g=group_fixture.GroupCheckoutTest('test_two_previews_only_one_can_commit_and_new_session_can_recover');g.setUp()
        try:
            g.selections();preview=g.preview();order=group_fixture.group_checkout.approve(g.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,g.gid,preview['checkout_id'],'order')['order_id']
            self.assertEqual(outbox.customer_status(g.db,2,order),{'status':'pending'})
            self.assertEqual(outbox.customer_status(g.db,999,order),{'status':'unknown'})
            self.assertEqual(commerce.track(g.db,1,order,cancel=True)['state'],'CANCELLED')
            with connect(g.db) as db:
                self.assertEqual(db.execute('SELECT sequence,kind FROM order_lifecycle_outbox_v1 WHERE order_id=? ORDER BY sequence',(order,)).fetchall(),[(1,'PLACED'),(2,'CANCELLED')])
                self.assertEqual(db.execute('SELECT count(*) FROM group_order_outbox_v1 WHERE order_id=?',(order,)).fetchone()[0],1)
        finally:g.tearDown()

    def test_backfill_after_upgrade_uses_authoritative_legacy_order(self):
        from backend import accounts
        with connect(self.db) as db:
            db.execute('DROP TRIGGER order_lifecycle_placed_v1');db.execute('DROP TRIGGER order_lifecycle_cancelled_v1')
            db.execute('DROP TABLE order_lifecycle_events_v1');db.execute('DROP TABLE order_lifecycle_projection_v1')
            db.execute('DROP TABLE order_lifecycle_outbox_v1')
            db.execute("DELETE FROM schema_migrations WHERE name='031_order_lifecycle_outbox.sql'")
        commerce.track(self.db,1,self.order,now=1002,cancel=True)
        accounts.migration(self.db)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT sequence,kind FROM order_lifecycle_outbox_v1 WHERE order_id=? ORDER BY sequence',(self.order,)).fetchall(),[(1,'PLACED'),(2,'CANCELLED')])
