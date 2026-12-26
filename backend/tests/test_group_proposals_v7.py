"""Reviewed, owner-scoped group selections are never implicit checkout."""
from hashlib import sha256
import unittest
from backend import collaborative_groups as groups, group_allocation, group_proposals
from backend.dev_api import connect
from backend.tests import test_group_allocation_v6 as fixture

class GroupProposalTest(unittest.TestCase):
    def setUp(self):
        fixture.GroupAllocationTest.setUp(self)
        self.tokens={uid:'synthetic-group-bearer-'+str(uid) for uid in (1,2,3)}
        with connect(self.db) as db:
            db.executemany('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',[(sha256(value.encode()).hexdigest(),uid) for uid,value in self.tokens.items()])
    def tearDown(self):fixture.GroupAllocationTest.tearDown(self)
    def make(self):
        slots=fixture.GroupAllocationTest.slots(self);revision=groups.inspect(self.db,1,self.gid)['revision']
        plan=group_allocation.plan(self.db,1,self.gid,revision,slots)
        self.assertEqual(plan['status'],'FEASIBLE')
        assignment=[item['dish_id'] for item in plan['assignments']]
        return group_proposals.create(self.db,1,self.tokens[1],self.gid,revision,slots,assignment,plan['bindings'])
    def test_each_affected_member_approves_and_replay_does_not_duplicate(self):
        pid=self.make()['proposal_id'];self.assertEqual(len(group_proposals.list_active(self.db,2,self.gid)['proposal_ids']),1)
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)
        for uid in (1,2,3):
            review=group_proposals.inspect(self.db,uid,self.gid,pid)
            self.assertTrue(review['approval_required']);self.assertNotIn('allergens',str(review))
            group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,pid)
        self.assertTrue(group_proposals.inspect(self.db,1,self.gid,pid)['all_approved'])
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,2,self.tokens[2],self.gid,pid)
        result=group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)
        self.assertEqual(result['status'],'COMMITTED');self.assertFalse(result['replayed'])
        self.assertTrue(group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)['replayed'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_changed_account_or_group_invalidates_approvals(self):
        pid=self.make()['proposal_id'];group_proposals.approve(self.db,1,self.tokens[1],self.gid,pid)
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
        with self.assertRaises(groups.GroupConflict):group_proposals.approve(self.db,2,self.tokens[2],self.gid,pid)
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)
    def test_owner_session_revocation_blocks_approval_and_application(self):
        pid=self.make()['proposal_id']
        with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(sha256(self.tokens[2].encode()).hexdigest(),))
        with self.assertRaises(groups.GroupConflict):group_proposals.approve(self.db,2,self.tokens[2],self.gid,pid)

def _apply_then_wait(path,token,group_id,proposal_id,queue):
    import time
    result=group_proposals.apply(path,1,token,group_id,proposal_id)
    queue.put(result['result_revision']);time.sleep(30)

class GroupProposalProcessTest(unittest.TestCase):
    def setUp(self):GroupProposalTest.setUp(self)
    def tearDown(self):GroupProposalTest.tearDown(self)
    def test_sigkill_after_group_commit_has_one_authoritative_outcome(self):
        import multiprocessing,signal
        pid=GroupProposalTest.make(self)['proposal_id']
        for uid in (1,2,3):group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,pid)
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        child=ctx.Process(target=_apply_then_wait,args=(self.db,self.tokens[1],self.gid,pid,queue));child.start()
        try:
            revision=queue.get(timeout=15);child.kill();child.join(5);self.assertEqual(child.exitcode,-signal.SIGKILL)
            result=group_proposals.inspect(self.db,2,self.gid,pid)
            self.assertEqual((result['status'],result['result_revision']),('COMMITTED',revision))
            self.assertIn(pid,group_proposals.list_active(self.db,1,self.gid)['proposal_ids'])
            self.assertTrue(group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)['replayed'])
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM group_proposals_v1 WHERE state="COMMITTED"').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],3)
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
        finally:
            if child.is_alive():child.terminate();child.join(5)
            queue.close()
