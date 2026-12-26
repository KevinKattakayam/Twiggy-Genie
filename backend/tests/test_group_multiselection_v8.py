"""Bounded multi-selection group planning, review and simulated checkout."""
import itertools
import unittest
from backend import collaborative_groups as groups, group_allocation, group_allocation_verifier, group_checkout, group_proposals
from backend.tests.test_group_checkout_v7 import GroupCheckoutTest, TOKENS, SESSION

class GroupMultiSelectionTest(unittest.TestCase):
    def setUp(self):
        GroupCheckoutTest.setUp(self)
        state=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[
            {'dish_id':'d4','quantity':1,'locked':True},{'dish_id':'d1','quantity':1,'locked':False}])
    def tearDown(self):GroupCheckoutTest.tearDown(self)
    def slots(self):
        members=groups.inspect(self.db,1,self.gid)['members']; own=groups.inspect(self.db,2,self.gid)['member_id']
        result=[]
        for member in members:
            result.append({'member_id':member['member_id'],'quantity':1,'candidates':['d4']})
            if member['member_id']==own:result.append({'member_id':own,'quantity':1,'candidates':['d1','d4']})
        return result
    def test_multislot_review_apply_and_checkout_preserve_lock(self):
        slots=self.slots();rev=groups.inspect(self.db,1,self.gid)['revision']
        result=group_allocation.plan(self.db,1,self.gid,rev,slots)
        self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(result['independent_verification'],'VERIFIED')
        choices=[entry['dish_id'] for entry in result['assignments']]
        feasible=[]
        for choice in itertools.product(*(s['candidates'] for s in slots)):
            checked=group_allocation_verifier.verify(self.db,1,self.gid,rev,slots,choice)
            if checked['status']=='VERIFIED':feasible.append(checked['subtotal_paise'])
        self.assertEqual(result['subtotal_paise'],min(feasible))
        prop=group_proposals.create(self.db,1,TOKENS[1],self.gid,rev,slots,choices,result['bindings'])
        pid=prop['proposal_id']
        for uid in (1,3):group_proposals.approve(self.db,uid,TOKENS[uid],self.gid,pid)
        group_proposals.apply(self.db,1,TOKENS[1],self.gid,pid)
        view=groups.inspect(self.db,2,self.gid)
        self.assertTrue(any(item['dish_id']=='d4' and item['locked'] for member in view['members'] for item in member['items']))
        preview=group_checkout.preview(self.db,1,TOKENS[1],SESSION,self.gid,view['revision'])
        placed=group_checkout.approve(self.db,1,TOKENS[1],SESSION,self.gid,preview['checkout_id'],'order')
        self.assertEqual(placed['status'],'COMMITTED')
        self.assertEqual(group_checkout.status(self.db,2,self.gid,preview['checkout_id'])['order_id'],placed['order_id'])
    def test_changed_multi_item_owner_must_approve_and_lock_survives(self):
        from backend.dev_api import connect
        with connect(self.db) as db:db.execute('UPDATE users SET budget=1000 WHERE id=2')
        state=groups.inspect(self.db,1,self.gid);groups.set_budget(self.db,1,self.gid,state['revision'],150000,shared=True)
        slots=self.slots();own=groups.inspect(self.db,2,self.gid)['member_id']
        for slot in slots:
            if slot['member_id']==own and 'd1' in slot['candidates']:
                slot['quantity']=2;slot['candidates']=['d1']
        rev=groups.inspect(self.db,1,self.gid)['revision']
        result=group_allocation.plan(self.db,1,self.gid,rev,slots)
        self.assertEqual(result['status'],'FEASIBLE')
        proposal=group_proposals.create(self.db,1,TOKENS[1],self.gid,rev,slots,[item['dish_id'] for item in result['assignments']],result['bindings'])
        pid=proposal['proposal_id'];review=group_proposals.inspect(self.db,2,self.gid,pid)
        my_change=next(change for change in review['changes'] if change['mine'])
        self.assertEqual(len(my_change['after_items']),2)
        for uid in (1,3):group_proposals.approve(self.db,uid,TOKENS[uid],self.gid,pid)
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,1,TOKENS[1],self.gid,pid)
        group_proposals.approve(self.db,2,TOKENS[2],self.gid,pid)
        group_proposals.apply(self.db,1,TOKENS[1],self.gid,pid)
        mine=next(member for member in groups.inspect(self.db,2,self.gid)['members'] if member['mine'])
        self.assertEqual({(item['dish_id'],item['quantity'],item['locked']) for item in mine['items']},{('d1',2,False),('d4',1,True)})
    def test_multi_slot_budget_is_sum_and_locks_cannot_be_omitted(self):
        slots=self.slots();rev=groups.inspect(self.db,1,self.gid)['revision']
        own=groups.inspect(self.db,2,self.gid)['member_id']
        selection=['d1' if slot['member_id']==own and 'd1' in slot['candidates'] else 'd4' for slot in slots]
        state=groups.inspect(self.db,2,self.gid);groups.set_budget(self.db,2,self.gid,state['revision'],30000)
        rev=groups.inspect(self.db,1,self.gid)['revision']
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,rev,slots,selection)['status'],'INVALID')
        candidate=['d1' if slot['member_id']==own else 'd4' for slot in slots]
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,rev,slots,candidate)['status'],'INVALID')
