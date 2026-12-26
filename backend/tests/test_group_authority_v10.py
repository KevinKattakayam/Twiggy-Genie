"""Group operations enforce a middleware-derived bearer under SQLite lock."""
from hashlib import sha256
import multiprocessing
import time
import unittest
from backend import collaborative_groups as groups
from backend.dev_api import connect
from backend.tests import test_collaborative_groups as fixture

HOST_TOKEN='synthetic-group-host-token'
PARTICIPANT_TOKEN='synthetic-group-participant-token'
HOST=sha256(HOST_TOKEN.encode()).hexdigest()
PARTICIPANT=sha256(PARTICIPANT_TOKEN.encode()).hexdigest()


def _competing_budget(path,gid,revision,started,queue):
    started.set()
    try:
        groups.set_budget(path,1,gid,revision,15000,shared=True,bearer_digest=HOST)
        queue.put('COMMITTED')
    except groups.GroupConflict:queue.put('REJECTED')


class GroupAuthorityTest(unittest.TestCase):
    def setUp(self):
        fixture.CollaborativeGroupsTest.setUp(self)
        with connect(self.db) as db:
            db.execute('INSERT INTO accounts(user_id,username,password_hash) VALUES(1,?,?)',('group-auth-host','unused'))
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,1)',(HOST,))
            db.execute('INSERT INTO account_sessions(token_hash,expires_at) VALUES(?,?)',(HOST,time.time()+300))
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,2)',(PARTICIPANT,))

    def tearDown(self):fixture.CollaborativeGroupsTest.tearDown(self)

    def test_revocation_blocks_all_supported_group_operations_and_inspection(self):
        invitation=groups.invite(self.db,1,self.gid,1,bearer_digest=HOST)
        joined=groups.join(self.db,2,invitation['token'],bearer_digest=PARTICIPANT)
        rev=joined['revision'];pending=groups.invite(self.db,1,self.gid,rev,bearer_digest=HOST)
        rev=pending['revision'];view=groups.inspect(self.db,1,self.gid,bearer_digest=HOST)
        with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(HOST,))
        cases=[lambda:groups.create(self.db,1,bearer_digest=HOST),
               lambda:groups.invite(self.db,1,self.gid,rev,bearer_digest=HOST),
               lambda:groups.revoke(self.db,1,self.gid,pending['invite_id'],rev,bearer_digest=HOST),
               lambda:groups.remove_member(self.db,1,self.gid,joined['member_id'],rev,bearer_digest=HOST),
               lambda:groups.set_budget(self.db,1,self.gid,rev,20000,shared=True,bearer_digest=HOST),
               lambda:groups.set_requirements(self.db,1,self.gid,rev,0,{'quantity':1},bearer_digest=HOST),
               lambda:groups.select(self.db,1,self.gid,rev,view['selection_revision'],[],bearer_digest=HOST),
               lambda:groups.inspect(self.db,1,self.gid,bearer_digest=HOST)]
        for action in cases:
            with self.subTest(action=action),self.assertRaises(groups.GroupConflict):action()
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT revision FROM collaborative_groups_v1 WHERE group_id=?',(self.gid,)).fetchone()[0],rev)
            self.assertEqual(db.execute('SELECT count(*) FROM collaborative_members_v1 WHERE group_id=?',(self.gid,)).fetchone()[0],2)
            self.assertEqual(db.execute('SELECT revoked FROM collaborative_invites_v1 WHERE invite_id=?',(pending['invite_id'],)).fetchone()[0],0)

    def test_revoked_participant_cannot_join_and_expiry_blocks_inspection(self):
        invitation=groups.invite(self.db,1,self.gid,1,bearer_digest=HOST)
        with connect(self.db) as db:
            db.execute('DELETE FROM tokens WHERE token_hash=?',(PARTICIPANT,))
            db.execute('UPDATE account_sessions SET expires_at=0 WHERE token_hash=?',(HOST,))
        with self.assertRaises(groups.GroupConflict):groups.join(self.db,2,invitation['token'],bearer_digest=PARTICIPANT)
        with self.assertRaises(groups.GroupConflict):groups.inspect(self.db,1,self.gid,bearer_digest=HOST)
        with connect(self.db) as db:self.assertIsNone(db.execute('SELECT used_by FROM collaborative_invites_v1 WHERE invite_id=?',(invitation['invite_id'],)).fetchone()[0])

    def test_competing_process_revoke_before_mutation_rejects(self):
        ctx=multiprocessing.get_context('spawn');started=ctx.Event();queue=ctx.Queue()
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            process=ctx.Process(target=_competing_budget,args=(self.db,self.gid,1,started,queue));process.start()
            try:
                self.assertTrue(started.wait(10))
                db.execute('DELETE FROM tokens WHERE token_hash=?',(HOST,));db.commit()
                process.join(15);self.assertEqual(process.exitcode,0);self.assertEqual(queue.get(timeout=3),'REJECTED')
            finally:
                if process.is_alive():process.kill();process.join(5)
                queue.close()
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT revision,shared_budget_paise FROM collaborative_groups_v1 WHERE group_id=?',(self.gid,)).fetchone(),(1,30000))

    def test_revoked_bearer_cannot_read_or_plan_group_evidence(self):
        from backend import group_allocation,group_allocation_verifier,group_proposals,group_checkout,group_outbox,order_lifecycle_outbox
        member=groups.inspect(self.db,1,self.gid,bearer_digest=HOST)['member_id']
        slots=[{'member_id':member,'quantity':1,'candidates':['d4']}]
        with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(HOST,))
        cases=[lambda:group_allocation.plan(self.db,1,self.gid,1,slots,bearer_digest=HOST),
               lambda:group_allocation.repair(self.db,1,self.gid,1,slots,bearer_digest=HOST),
               lambda:group_allocation_verifier.verify(self.db,1,self.gid,1,slots,['d4'],bearer_digest=HOST),
               lambda:group_proposals.list_active(self.db,1,self.gid,bearer_digest=HOST),
               lambda:group_proposals.inspect(self.db,1,self.gid,'synthetic_proposal_01',bearer_digest=HOST),
               lambda:group_checkout.status(self.db,1,self.gid,'synthetic_checkout_01',bearer_digest=HOST),
               lambda:group_checkout.recent(self.db,1,self.gid,bearer_digest=HOST),
               lambda:group_checkout.track(self.db,1,self.gid,'synthetic_order_01',bearer_digest=HOST),
               lambda:group_outbox.customer_status(self.db,1,self.gid,'synthetic_order_01',bearer_digest=HOST),
               lambda:order_lifecycle_outbox.customer_status(self.db,1,'synthetic_order_01',bearer_digest=HOST)]
        for action in cases:
            with self.subTest(action=action),self.assertRaises(groups.GroupConflict):action()
