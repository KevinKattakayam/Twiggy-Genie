"""Independent synthetic collaboration, isolation and concurrency tests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import json
import multiprocessing
import tempfile
import unittest
from unittest.mock import patch
from backend import accounts, commerce, collaborative_groups as groups, recovery
from backend.dev_api import connect, initialize
from backend.tests.test_commerce import FIXTURE


def _competing_selection(path,group_id,uid,revision,selection_revision,barrier,queue):
    barrier.wait()
    try:
        result=groups.select(path,uid,group_id,revision,selection_revision,[{'dish_id':'d4','quantity':1,'locked':False}])
        queue.put(result['revision'])
    except groups.GroupConflict:
        queue.put('conflict')


class CollaborativeGroupsTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=str(Path(self.tmp.name)/'test.sqlite')
        initialize(self.db)
        with connect(self.db) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500),(3,'veg','[]','Pune',500)])
        commerce.setup(self.db,FIXTURE);recovery.setup(self.db);accounts.migration(self.db)
        self.group=groups.create(self.db,1,30000);self.gid=self.group['group_id']
    def tearDown(self):self.tmp.cleanup()
    def add(self,uid=2):
        revision=groups.inspect(self.db,1,self.gid)['revision']
        invitation=groups.invite(self.db,1,self.gid,revision)
        member=groups.join(self.db,uid,invitation['token'])
        return invitation,member
    def test_invite_join_one_time_and_secret_hash_only(self):
        invite,member=self.add()
        self.assertEqual(groups.join(self.db,2,invite['token'])['member_id'],member['member_id'])
        with self.assertRaises(groups.GroupConflict):groups.join(self.db,3,invite['token'])
        with sqlite3.connect(self.db) as db:
            stored=db.execute('SELECT token_hash FROM collaborative_invites_v1').fetchone()[0]
            self.assertNotEqual(stored,invite['token']);self.assertNotIn(invite['token'],str(db.execute('SELECT * FROM collaborative_invites_v1').fetchall()))
    def test_membership_revocation_removal_and_isolation(self):
        invite,member=self.add(); revision=groups.inspect(self.db,1,self.gid)['revision']
        with self.assertRaises(groups.GroupConflict):groups.inspect(self.db,3,self.gid)
        with self.assertRaises(groups.GroupConflict):groups.remove_member(self.db,2,self.gid,member['member_id'],revision)
        groups.remove_member(self.db,1,self.gid,member['member_id'],revision)
        with self.assertRaises(groups.GroupConflict):groups.join(self.db,2,invite['token'])
        revision=groups.inspect(self.db,1,self.gid)['revision']
        other=groups.invite(self.db,1,self.gid,revision)
        groups.revoke(self.db,1,self.gid,other['invite_id'],other['revision'])
        with self.assertRaises(groups.GroupConflict):groups.join(self.db,3,other['token'])
    def test_invitation_expiry(self):
        invitation=groups.invite(self.db,1,self.gid,1,60)
        with patch('backend.collaborative_groups.time.time',return_value=invitation['expires_at']):
            with self.assertRaises(groups.GroupConflict):groups.join(self.db,2,invitation['token'])
    def test_choices_owner_locks_and_revalidation(self):
        self.add();g=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,g['revision'],g['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        g=groups.inspect(self.db,2,self.gid)
        with self.assertRaises(groups.GroupConflict):groups.select(self.db,2,self.gid,g['revision'],g['selection_revision'],[{'dish_id':'d4','quantity':2,'locked':False}])
        groups.select(self.db,2,self.gid,g['revision'],g['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}])
        with connect(self.db) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in menu for d in r['dishes'] if d['id']=='d4')['allergens']=['milk']
            db.execute('UPDATE development_catalog SET restaurants=?',(commerce.canonical(menu),))
        g=groups.inspect(self.db,1,self.gid)
        participant=next(m for m in g['members'] if m['role']=='PARTICIPANT')
        self.assertEqual(participant['status'],'NEEDS_REVIEW')
        self.assertNotIn('allergens',str(g));self.assertFalse(g['checkout_available'])
        participant_view=groups.inspect(self.db,2,self.gid)
        with self.assertRaises(groups.GroupConflict):
            groups.select(self.db,2,self.gid,participant_view['revision'],participant_view['selection_revision'],[{'dish_id':'d4','quantity':2,'locked':False}])
    def test_concurrent_versioned_edits(self):
        self.add();g1=groups.inspect(self.db,1,self.gid);g2=groups.inspect(self.db,2,self.gid)
        def edit(data):
            uid,g=data
            try:return groups.select(self.db,uid,self.gid,g['revision'],g['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}])['revision']
            except groups.GroupConflict:return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(edit,[(1,g1),(2,g2)]))
        self.assertIn('conflict',outcomes);self.assertEqual(sum(isinstance(x,int) for x in outcomes),1)
        self.assertEqual(sum(len(m['items']) for m in groups.inspect(self.db,1,self.gid)['members']),1)
    def test_account_allergen_is_enforced_for_personal_selection(self):
        self.add()
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["peanut"]',))
        state=groups.inspect(self.db,2,self.gid)
        with self.assertRaises(groups.GroupConflict):
            groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d2','quantity':1,'locked':False}])
        self.assertFalse(next(m for m in groups.inspect(self.db,2,self.gid)['members'] if m['mine'])['items'])

    def test_competing_independent_processes(self):
        self.add();first=groups.inspect(self.db,1,self.gid);second=groups.inspect(self.db,2,self.gid)
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        workers=[ctx.Process(target=_competing_selection,args=(self.db,self.gid,uid,g['revision'],g['selection_revision'],barrier,queue)) for uid,g in [(1,first),(2,second)]]
        for worker in workers:worker.start()
        try:
            for worker in workers:worker.join(15)
            self.assertTrue(all(worker.exitcode==0 for worker in workers))
            results=[queue.get(timeout=3) for _ in workers]
            self.assertIn('conflict',results);self.assertEqual(sum(type(v) is int for v in results),1)
            self.assertEqual(sum(len(m['items']) for m in groups.inspect(self.db,1,self.gid)['members']),1)
        finally:
            for worker in workers:
                if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()

    def test_two_participants_have_independent_selections(self):
        self.add(2);self.add(3)
        for uid in (2,3):
            state=groups.inspect(self.db,uid,self.gid)
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        state=groups.inspect(self.db,1,self.gid)
        self.assertEqual(len(state['members']),3)
        self.assertEqual(sum(len(member['items']) for member in state['members']),2)
        with self.assertRaises(groups.GroupConflict):
            groups.select(self.db,1,self.gid,state['revision']-1,state['selection_revision'],[])
        self.assertEqual(sum(len(member['items']) for member in groups.inspect(self.db,1,self.gid)['members']),2)

    def test_budget_is_reviewed_without_checkout_authority(self):
        self.add();g=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,g['revision'],g['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}])
        g=groups.inspect(self.db,1,self.gid)
        groups.set_budget(self.db,1,self.gid,g['revision'],0,shared=True)
        g=groups.inspect(self.db,1,self.gid)
        self.assertEqual(g['budget_status'],'NEEDS_REVIEW');self.assertEqual(g['checkout_authorization'],'NOT_GRANTED')
