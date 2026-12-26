"""Participant-scoped requirements, policy composition and group revisions."""
import unittest
from backend import collaborative_groups as groups
from backend.dev_api import connect
from backend.tests import test_collaborative_groups as fixture

class GroupRequirementsTest(unittest.TestCase):
    def setUp(self):fixture.CollaborativeGroupsTest.setUp(self)
    def tearDown(self):fixture.CollaborativeGroupsTest.tearDown(self)
    def add(self,uid=2):return fixture.CollaborativeGroupsTest.add(self,uid)
    def test_owner_scope_revision_and_privacy(self):
        _,member=self.add();state=groups.inspect(self.db,2,self.gid)
        result=groups.set_requirements(self.db,2,self.gid,state['revision'],0,{'diet':'jain','allergens':['milk'],'quantity':1,'cuisine':'Coastal'})
        self.assertEqual(result['status'],'REVIEW_REQUIRED')
        own=groups.inspect(self.db,2,self.gid);host=groups.inspect(self.db,1,self.gid)
        self.assertEqual(own['own_requirements']['values']['allergens'],['milk'])
        self.assertNotIn('milk',str(host));self.assertEqual(host['own_requirements']['revision'],0)
        self.assertEqual(next(m for m in host['members'] if m['member_id']==member['member_id'])['status'],'NEEDS_REVIEW')
        with self.assertRaises(groups.GroupConflict):groups.set_requirements(self.db,2,self.gid,own['revision'],0,{})
        with self.assertRaises(groups.GroupConflict):groups.set_requirements(self.db,3,self.gid,own['revision'],0,{})
        changed=groups.set_requirements(self.db,2,self.gid,own['revision'],1,{'diet':'jain'})
        self.assertEqual(changed['requirement_id'],result['requirement_id']);self.assertEqual(changed['requirements_revision'],2)
        host=groups.inspect(self.db,1,self.gid)
        groups.remove_member(self.db,1,self.gid,member['member_id'],host['revision'])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM collaborative_requirements_v1').fetchone()[0],0)
    def test_account_and_personal_constraints_intersect_and_unknown_spice_fails_closed(self):
        self.add();state=groups.inspect(self.db,2,self.gid)
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["peanut"]',))
        groups.set_requirements(self.db,2,self.gid,state['revision'],0,{'allergens':['milk'],'quantity':1})
        state=groups.inspect(self.db,2,self.gid)
        for dish in ('d1','d2'):
            with self.assertRaises(groups.GroupConflict):groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':dish,'quantity':1,'locked':False}])
        groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        state=groups.inspect(self.db,2,self.gid)
        groups.set_requirements(self.db,2,self.gid,state['revision'],1,{'max_spice_level':2})
        state=groups.inspect(self.db,2,self.gid)
        self.assertEqual(next(x for x in state['members'] if x['mine'])['status'],'NEEDS_REVIEW')
        self.assertEqual(next(x for x in state['members'] if x['mine'])['items'][0]['dish_id'],'d4')
        with self.assertRaises(groups.GroupConflict):groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
    def test_validate_spice_and_quantities(self):
        self.add();state=groups.inspect(self.db,2,self.gid)
        for values in ({'min_spice_level':4,'max_spice_level':2},{'quantity':True},{'allergens':['']},{'unknown':'x'}):
            with self.assertRaises(groups.GroupConflict):groups.set_requirements(self.db,2,self.gid,state['revision'],0,values)
        groups.set_requirements(self.db,2,self.gid,state['revision'],0,{'quantity':2})
        state=groups.inspect(self.db,2,self.gid)
        with self.assertRaises(groups.GroupConflict):groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}])
        groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':2,'locked':False}])
