"""Independent synthetic group repair tests; no commerce authority granted."""
import json
import unittest
from contextlib import closing
from backend import collaborative_groups as groups, group_allocation, group_allocation_verifier
from backend.dev_api import connect
from backend.tests import test_collaborative_groups as fixture

class GroupRepairTest(unittest.TestCase):
    def setUp(self):
        fixture.CollaborativeGroupsTest.setUp(self)
        fixture.CollaborativeGroupsTest.add(self,2)
        fixture.CollaborativeGroupsTest.add(self,3)
        host=groups.inspect(self.db,1,self.gid)
        groups.set_budget(self.db,1,self.gid,host['revision'],100000,shared=True)
    def tearDown(self):fixture.CollaborativeGroupsTest.tearDown(self)
    def select(self,uid,dish,locked):
        state=groups.inspect(self.db,uid,self.gid)
        groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':dish,'quantity':1,'locked':locked}])
    def disable(self,dish,remove=False):
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:
                for item in restaurant['dishes']:
                    if item['id']==dish:item['available']=False
                if remove:restaurant['dishes']=[item for item in restaurant['dishes'] if item['id']!=dish]
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
    def slots(self):
        state=groups.inspect(self.db,1,self.gid)
        return state,[{'member_id':m['member_id'],'quantity':1,'candidates':['d1','d4']} for m in state['members']]
    def test_repair_preserves_locked_choice_and_new_member_with_no_mutation(self):
        self.select(1,'d4',True);self.select(2,'d1',False);self.disable('d1')
        before,slots=self.slots();result=group_allocation.repair(self.db,1,self.gid,before['revision'],slots)
        self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(result['independent_verification'],'VERIFIED')
        self.assertEqual(result['authorization'],'NOT_GRANTED')
        changes=result['repair_review']['changes'];self.assertCountEqual([c['outcome'] for c in changes],['PRESERVED','REPLACED','NEW_SELECTION'])
        locked=next(m['member_id'] for m in before['members'] if m['mine'])
        self.assertEqual(next(c for c in changes if c['member_id']==locked)['after']['dish_id'],'d4')
        self.assertEqual(result['repair_review']['price_basis'],'CURRENT_LISTINGS_NOT_HISTORICAL')
        self.assertEqual(result['repair_review']['minimum_change_scope'],'DECLARED_CANDIDATE_POOL_ONLY')
        self.assertEqual(groups.inspect(self.db,1,self.gid)['members'],before['members'])
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],2)
        assignment=[a['dish_id'] for a in result['assignments']]
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,before['revision'],slots,assignment,expected_bindings=result['bindings'])['status'],'VERIFIED')
    def test_selected_disruption_matches_exhaustive_reference(self):
        import itertools
        self.select(1,'d4',True);self.select(2,'d1',False);self.disable('d1')
        before,slots=self.slots();result=group_allocation.repair(self.db,1,self.gid,before['revision'],slots)
        self.assertEqual(result['status'],'FEASIBLE')
        originals={m['member_id']:(m['items'][0]['dish_id'] if m['items'] else None) for m in before['members']}
        candidates=[]
        for assignment in itertools.product(*(s['candidates'] for s in slots)):
            verdict=group_allocation_verifier.verify(self.db,1,self.gid,before['revision'],slots,assignment)
            if verdict['status']=='VERIFIED':
                candidates.append(sum(s['quantity'] for s,d in zip(slots,assignment) if originals[s['member_id']]!=d))
        selected=sum(s['quantity'] for s,d in zip(slots,result['assignments']) if originals[s['member_id']]!=d['dish_id'])
        self.assertEqual(selected,min(candidates));self.assertTrue(result['repair_review']['minimum_change_proven'])

    def test_locked_missing_dish_never_silently_replaced(self):
        self.select(1,'d1',True);self.select(2,'d4',False);self.disable('d1',remove=True)
        before,slots=self.slots();result=group_allocation.repair(self.db,1,self.gid,before['revision'],slots)
        self.assertNotEqual(result['status'],'FEASIBLE');self.assertEqual(result['authorization'],'NOT_GRANTED')
        self.assertEqual(result['repair_conflicts']['scope'],'DECLARED_CANDIDATE_POOL_ONLY')
        self.assertEqual(next(m for m in before['members'] if m['mine'])['items'][0]['dish_id'],'d1')
    def test_changed_restrictions_and_catalog_bindings_require_reverification(self):
        self.select(1,'d4',True);self.select(2,'d1',False)
        before,slots=self.slots();result=group_allocation.repair(self.db,1,self.gid,before['revision'],slots)
        self.assertEqual(result['status'],'FEASIBLE')
        with connect(self.db) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=2',('['+'"milk"'+']',))
        choices=[a['dish_id'] for a in result['assignments']]
        fresh=group_allocation_verifier.verify(self.db,1,self.gid,before['revision'],slots,choices,expected_bindings=result['bindings'])
        # Even direct account updates lacking revision changes are checked again.
        self.assertTrue(any(c['before'] and c['before']['dish_id']=='d1' and c['after']['dish_id']=='d1' for c in result['repair_review']['changes']))
        self.assertEqual(fresh['status'],'INVALID')
        self.disable('d1')
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,before['revision'],slots,choices,expected_bindings=result['bindings'])['status'],'STALE')
        self.assertNotIn('milk',str(result))
    def test_unselected_group_and_non_host_do_not_gain_authority(self):
        state,slots=self.slots()
        self.assertEqual(group_allocation.repair(self.db,1,self.gid,state['revision'],slots)['status'],'NO_PRIOR_SELECTIONS')
        with self.assertRaises(groups.GroupConflict):group_allocation.repair(self.db,2,self.gid,state['revision'],slots)
