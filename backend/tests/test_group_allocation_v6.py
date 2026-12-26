"""Group solver versus independently enumerated synthetic allocations."""
import itertools
import unittest
from backend import collaborative_groups as groups, group_allocation, group_allocation_verifier
from backend.dev_api import connect
from backend.tests import test_collaborative_groups as fixture

class GroupAllocationTest(unittest.TestCase):
    def setUp(self):
        fixture.CollaborativeGroupsTest.setUp(self)
        fixture.CollaborativeGroupsTest.add(self,2);fixture.CollaborativeGroupsTest.add(self,3)
        state=groups.inspect(self.db,1,self.gid)
        groups.set_budget(self.db,1,self.gid,state['revision'],100000,shared=True)
    def tearDown(self):fixture.CollaborativeGroupsTest.tearDown(self)
    def slots(self):
        view=groups.inspect(self.db,1,self.gid)
        return [{'member_id':m['member_id'],'quantity':1,'candidates':['d1','d4']} for m in view['members']]
    def test_all_participants_independent_reference_and_no_side_effects(self):
        slots=self.slots();revision=groups.inspect(self.db,1,self.gid)['revision']
        result=group_allocation.plan(self.db,1,self.gid,revision,slots)
        self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(result['independent_verification'],'VERIFIED')
        self.assertEqual(result['authorization'],'NOT_GRANTED');self.assertEqual(len(result['assignments']),3)
        self.assertEqual(result['solver_contract']['optimality_scope'],'DECLARED_SPACE_ONLY')
        feasible=[]
        for candidate in itertools.product(*(x['candidates'] for x in slots)):
            verdict=group_allocation_verifier.verify(self.db,1,self.gid,revision,slots,candidate)
            if verdict['status']=='VERIFIED':feasible.append(verdict['subtotal_paise'])
        self.assertEqual(result['subtotal_paise'],min(feasible))
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_personal_allergen_lock_and_cross_account_denial(self):
        view=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,view['revision'],view['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=3',('["milk"]',))
        slots=self.slots();view=groups.inspect(self.db,1,self.gid);revision=view['revision']
        result=group_allocation.plan(self.db,1,self.gid,revision,slots)
        self.assertEqual(result['status'],'FEASIBLE')
        locked=next(m['member_id'] for m in view['members'] if m['role']=='PARTICIPANT' and m['items'])
        self.assertEqual(next(x['dish_id'] for x in result['assignments'] if x['member_id']==locked),'d4')
        other=groups.inspect(self.db,3,self.gid)['member_id']
        self.assertEqual(next(x['dish_id'] for x in result['assignments'] if x['member_id']==other),'d4')
        self.assertNotIn('milk',str(result))
        with self.assertRaises(groups.GroupConflict):group_allocation.plan(self.db,2,self.gid,revision,slots)
        altered=[{**s,'candidates':['d1']} if s['member_id']==locked else s for s in slots]
        self.assertEqual(group_allocation.plan(self.db,1,self.gid,revision,altered)['reason'],'locked_selection')
    def test_binding_change_revert_and_account_reverification(self):
        import json
        slots=self.slots();revision=groups.inspect(self.db,1,self.gid)['revision']
        result=group_allocation.plan(self.db,1,self.gid,revision,slots)
        assignment=[x['dish_id'] for x in result['assignments']]
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,revision,slots,assignment,expected_bindings=result['bindings'])['status'],'VERIFIED')
        with connect(self.db) as db:
            original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            updated=json.loads(original);updated[0]['dishes'][0]['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(updated),))
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))
        stale=group_allocation_verifier.verify(self.db,1,self.gid,revision,slots,assignment,expected_bindings=result['bindings'])
        self.assertEqual(stale['status'],'STALE')
        # External account edits are independently re-evaluated even if the
        # application-level cart revision was not advanced.
        result=group_allocation.plan(self.db,1,self.gid,revision,slots)
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=3',('["milk"]',))
        other=groups.inspect(self.db,3,self.gid)['member_id']
        candidate=['d1' if slot['member_id']==other else 'd4' for slot in slots]
        check=group_allocation_verifier.verify(self.db,1,self.gid,revision,slots,candidate,expected_bindings=result['bindings'])
        self.assertEqual(check['status'],'INVALID');self.assertNotIn('milk',str(check))

    def test_missing_member_and_multiple_selection_are_never_silently_dropped(self):
        slots=self.slots();view=groups.inspect(self.db,1,self.gid)
        with self.assertRaises(groups.GroupConflict):group_allocation.plan(self.db,1,self.gid,view['revision'],slots[:-1])
        member=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,member['revision'],member['selection_revision'],[
            {'dish_id':'d1','quantity':1,'locked':True},{'dish_id':'d4','quantity':1,'locked':True}])
        revision=groups.inspect(self.db,1,self.gid)['revision']
        result=group_allocation.plan(self.db,1,self.gid,revision,slots)
        self.assertEqual((result['status'],result['reason']),('UNSUPPORTED','multiple_selections_per_member'))

    def test_group_budget_and_stale_revision(self):
        slots=self.slots();state=groups.inspect(self.db,1,self.gid);old=state['revision']
        groups.set_budget(self.db,1,self.gid,old,10000,shared=True)
        with self.assertRaises(groups.GroupConflict):group_allocation.plan(self.db,1,self.gid,old,slots)
        result=group_allocation.plan(self.db,1,self.gid,old+1,slots)
        self.assertEqual(result['status'],'INFEASIBLE')
        self.assertEqual(result['solver_contract']['optimality_scope'],'DECLARED_SPACE_ONLY')
