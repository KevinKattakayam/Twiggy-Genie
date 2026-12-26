"""Synthetic group checkout, authorization, concurrency and restart checks."""
from hashlib import sha256
import multiprocessing
import signal
import time
import unittest
from backend import collaborative_groups as groups, group_checkout
from backend.dev_api import connect
from backend.tests import test_group_allocation_v6 as fixture

TOKENS={uid:'synthetic-group-checkout-token-'+str(uid) for uid in (1,2,3)}
SESSION='synthetic-group-checkout-session'

def _race(path,gid,checkout,barrier,queue):
    barrier.wait(10)
    try:queue.put(group_checkout.approve(path,1,TOKENS[1],SESSION,gid,checkout,'order'))
    except groups.GroupConflict:queue.put({'status':'REJECTED'})

def _commit_then_wait(path,gid,checkout,queue):
    queue.put(group_checkout.approve(path,1,TOKENS[1],SESSION,gid,checkout,'order'))
    time.sleep(30)

class GroupCheckoutTest(unittest.TestCase):
    def setUp(self):
        fixture.GroupAllocationTest.setUp(self)
        with connect(self.db) as db:
            db.executemany('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',[(sha256(token.encode()).hexdigest(),uid) for uid,token in TOKENS.items()])
    def tearDown(self):fixture.GroupAllocationTest.tearDown(self)
    def selections(self,quantity=1):
        for uid in (1,2,3):
            state=groups.inspect(self.db,uid,self.gid)
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':quantity,'locked':uid==2}])
    def preview(self):
        revision=groups.inspect(self.db,1,self.gid)['revision']
        return group_checkout.preview(self.db,1,TOKENS[1],SESSION,self.gid,revision)
    def test_stale_account_and_unauthorized_host_approval(self):
        self.selections();preview=self.preview();cid=preview['checkout_id']
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,2,TOKENS[2],'other-session',self.gid,cid,'order')
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,cid,'order')
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_expired_confirmation_and_session_change(self):
        self.selections();view=groups.inspect(self.db,1,self.gid)
        p=group_checkout.preview(self.db,1,TOKENS[1],SESSION,self.gid,view['revision'],now=100)
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],'different',self.gid,p['checkout_id'],'order',now=101)
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order',now=p['expires_at'])
    def test_competing_host_approvals_create_one_order_and_outbox(self):
        self.selections();p=self.preview();ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=_race,args=(self.db,self.gid,p['checkout_id'],barrier,queue)) for _ in range(2)]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            results=[queue.get(timeout=3),queue.get(timeout=3)]
            self.assertTrue(all(result['status']=='COMMITTED' for result in results));self.assertEqual(len({r['order_id'] for r in results}),1)
            self.assertEqual(sorted(r['replayed'] for r in results),[False,True]);order=results[0]['order_id']
            self.assertEqual(group_checkout.track(self.db,2,self.gid,order)['order_id'],order)
            self.assertEqual(group_checkout.status(self.db,3,self.gid,p['checkout_id'])['status'],'COMMITTED')
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM group_order_outbox_v1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM group_order_members_v1').fetchone()[0],3)
        finally:
            for worker in workers:
                if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()
    def test_sigkill_after_commit_recovers_same_order(self):
        self.selections();p=self.preview();ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=_commit_then_wait,args=(self.db,self.gid,p['checkout_id'],queue));worker.start()
        try:
            first=queue.get(timeout=10);worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
            self.assertEqual(group_checkout.status(self.db,1,self.gid,p['checkout_id'])['order_id'],first['order_id'])
            self.assertTrue(group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')['replayed'])
            with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        finally:
            if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()
    def test_competing_different_previews_cannot_duplicate_order(self):
        self.selections();p1=self.preview();p2=self.preview();ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=_race,args=(self.db,self.gid,p['checkout_id'],barrier,queue)) for p in (p1,p2)]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            results=[queue.get(timeout=3),queue.get(timeout=3)]
            self.assertEqual(sorted(r['status'] for r in results),['COMMITTED','REJECTED'])
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM group_order_outbox_v1').fetchone()[0],1)
        finally:
            for worker in workers:
                if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()

    def test_participant_edit_invalidates_preview_and_checkout_id_is_not_mcp_confirmation(self):
        from backend import commerce
        self.selections();p=self.preview()
        with self.assertRaises(commerce.Rejected):commerce.place(self.db,1,[],p['checkout_id'])
        state=groups.inspect(self.db,3,self.gid)
        groups.select(self.db,3,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':2,'locked':False}])
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_two_previews_only_one_can_commit_and_new_session_can_recover(self):
        self.selections();p1=self.preview();p2=self.preview()
        first=group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p1['checkout_id'],'order')
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p2['checkout_id'],'order')
        new_token='synthetic-new-account-session'
        with connect(self.db) as db:db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(new_token.encode()).hexdigest(),1))
        recovered=group_checkout.approve(self.db,1,new_token,'new-session',self.gid,p1['checkout_id'],'order')
        self.assertTrue(recovered['replayed']);self.assertEqual(first['order_id'],recovered['order_id'])
        self.assertEqual(group_checkout.status(self.db,999,self.gid,p1['checkout_id']),{'status':'UNKNOWN'})
        with self.assertRaises(groups.GroupConflict):group_checkout.track(self.db,999,self.gid,first['order_id'])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
    def test_outbox_failure_rolls_back_order_and_missing_evidence_is_unknown(self):
        import sqlite3
        self.selections();p=self.preview()
        with connect(self.db) as db:db.execute("CREATE TRIGGER synthetic_group_outbox_failure BEFORE INSERT ON group_order_outbox_v1 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT state FROM collaborative_groups_v1 WHERE group_id=?',(self.gid,)).fetchone()[0],'ACTIVE')
            self.assertEqual(db.execute('SELECT consumed FROM confirmations').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_members_v1').fetchone()[0],0)
            db.execute('DROP TRIGGER synthetic_group_outbox_failure')
        result=group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
        with connect(self.db) as db:db.execute('DELETE FROM group_order_outbox_v1 WHERE order_id=?',(result['order_id'],))
        self.assertEqual(group_checkout.status(self.db,1,self.gid,p['checkout_id']),{'status':'UNKNOWN'})
        self.assertEqual(group_checkout.recent(self.db,1,self.gid)['orders'][0]['status'],'UNKNOWN')
        with self.assertRaises(groups.GroupConflict):group_checkout.track(self.db,1,self.gid,result['order_id'])
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
    def test_missing_participant_mapping_is_unknown_not_success(self):
        self.selections();p=self.preview();result=group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
        with connect(self.db) as db:db.execute('DELETE FROM group_order_members_v1 WHERE order_id=? AND user_id=?',(result['order_id'],3))
        self.assertEqual(group_checkout.status(self.db,1,self.gid,p['checkout_id']),{'status':'UNKNOWN'})
        with self.assertRaises(groups.GroupConflict):group_checkout.track(self.db,1,self.gid,result['order_id'])
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')

    def test_expired_account_session_cannot_place(self):
        self.selections();p=self.preview();digest=sha256(TOKENS[1].encode()).hexdigest()
        with connect(self.db) as db:
            db.execute('INSERT INTO accounts VALUES(?,?,?)',(1,'synthetic-checkout-account','synthetic'))
            db.execute('INSERT INTO account_sessions VALUES(?,?)',(digest,time.time()-1))
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_full_recovery_identity_is_bound(self):
        from unittest.mock import patch
        class Binding:
            recovery_binding={'deployment':'synthetic-deployment','database':'synthetic-database','epoch':7}
        with patch.object(group_checkout.verifier,'current_bindings',return_value={'group_revision':1}):
            self.assertEqual(group_checkout._bindings(Binding(),1,'synthetic',1)['_recovery_binding'],Binding.recovery_binding)

    def test_high_value_needs_distinct_exact_second_approval(self):
        with connect(self.db) as db:db.execute('UPDATE users SET budget=10000')
        state=groups.inspect(self.db,1,self.gid);groups.set_budget(self.db,1,self.gid,state['revision'],1000000,shared=True)
        self.selections(4);p=self.preview();self.assertTrue(p['high_value_approval_required'])
        first=group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'order')
        self.assertEqual(first['status'],'HIGH_VALUE_APPROVAL_REQUIRED')
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'high_value',first['total_paise']-1)
        result=group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,p['checkout_id'],'high_value',first['total_paise'])
        self.assertEqual(result['status'],'COMMITTED')
