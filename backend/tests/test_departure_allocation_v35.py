"""Departure discovers and reviews whole-basket reallocations."""
import unittest

from backend import collaborative_groups as groups, group_mixed_basket as mixed
from backend import group_shared_basket as basket
from backend.tests import test_group_mixed_basket_v33 as fixture


class DepartureAllocationTest(unittest.TestCase):
    setUp = fixture.MixedBasketTests.setUp
    tearDown = fixture.MixedBasketTests.tearDown

    def _activate(self, owners):
        state=groups.inspect(self.db,1,self.gid)
        by_user={uid:groups.inspect(self.db,uid,self.gid)['member_id'] for uid in (1,2,3)}
        item={'selection_id':None,'dish_id':'d1','quantity':1,
              'shares':[{'member_id':by_user[uid],'weight':1} for uid in owners]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']
        return revision,basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])['items'][0]['selection_id']

    def test_two_shared_selections_reallocate_under_changed_budget(self):
        state=groups.inspect(self.db,1,self.gid)
        ids=[member['member_id'] for member in state['members']]
        shares=[{'member_id':member,'weight':1} for member in ids]
        items=[{'selection_id':None,'dish_id':dish,'quantity':1,'shares':shares}
               for dish in ('d1','d4')]
        review=basket.propose(self.db,1,self.gid,state['revision'],items,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']
        revision=groups.set_budget(self.db,3,self.gid,revision,17000,bearer_digest=self.digests[3])['revision']
        result=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        self.assertEqual(result['status'],'PREPARED',result)
        rid=result['alternatives'][0]['review_id']
        views=[mixed.inspect(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid]) for uid in (1,2,3)]
        self.assertLessEqual(views[2]['my_after_paise'],17000)
        self.assertEqual(sum(v['my_after_paise'] for v in views),views[0]['total_paise'])
        self.assertEqual({(i['dish_id'],i['quantity']) for i in views[0]['before_shared']},
                         {(i['dish_id'],i['quantity']) for i in views[0]['after_shared']})
        for uid in (1,2):mixed.approve(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,rid,bearer_digest=self.digests[3])
        self.assertEqual(mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['status'],'APPLIED')

    def test_departure_converts_final_shared_selection_only_after_unanimous_review(self):
        revision,selection=self._activate((2,3))
        before=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])
        result=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        self.assertEqual(result['status'],'PREPARED',result)
        current=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])
        self.assertEqual(current['items'][0]['selection_id'],selection)
        self.assertEqual(current,before)
        rid=result['alternatives'][0]['review_id']
        views=[mixed.inspect(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid]) for uid in (1,2,3)]
        self.assertEqual(views[2]['conversions'][0]['selection_id'],selection)
        self.assertEqual(views[2]['after_personal'],[{'dish_id':'d1','quantity':1,'locked':False}])
        self.assertEqual(sum(v['my_after_paise'] for v in views),views[0]['total_paise'])
        with self.assertRaises(groups.GroupConflict):groups.leave_reviewed(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        for uid in (1,2):mixed.approve(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,rid,bearer_digest=self.digests[3])
        revision=mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['group_revision']
        revision=groups.leave_reviewed(self.db,2,self.gid,revision,bearer_digest=self.digests[2])['group_revision']
        fresh=basket.rereview_current(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['review_id']
        for uid in (1,3):basket.approve(self.db,uid,self.gid,fresh,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,fresh,bearer_digest=self.digests[1])['group_revision']
        from backend import group_fractional_checkout as checkout
        from backend.tests import test_group_checkout_v7 as checkout_fixture
        draft=checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,revision)
        self.assertEqual(draft['snapshot']['items'][0]['quantity'],1)
        self.assertFalse(draft['snapshot']['fractional_shared'])
        self.assertEqual(checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,
                                          self.gid,draft['checkout_id'],'order')['status'],'COMMITTED')

    def test_final_conversion_respects_lock_and_remaining_owner_budget(self):
        revision,selection=self._activate((2,3))
        revision=basket.set_lock(self.db,3,self.gid,revision,selection,True,bearer_digest=self.digests[3])['group_revision']
        with self.assertRaises(groups.GroupConflict):mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        revision=basket.set_lock(self.db,3,self.gid,revision,selection,False,bearer_digest=self.digests[3])['group_revision']
        revision=groups.set_budget(self.db,3,self.gid,revision,100,bearer_digest=self.digests[3])['revision']
        result=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        self.assertEqual(result['alternatives'],[])
        self.assertEqual(basket.inspect_active(self.db,3,self.gid,bearer_digest=self.digests[3])['items'][0]['selection_id'],selection)

    def test_departing_owner_must_release_own_lock(self):
        revision,selection=self._activate((1,2,3))
        revision=basket.set_lock(self.db,2,self.gid,revision,selection,True,bearer_digest=self.digests[2])['group_revision']
        with self.assertRaises(groups.GroupConflict):
            mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        current=basket.inspect_active(self.db,2,self.gid,bearer_digest=self.digests[2])
        self.assertTrue(current['items'][0]['my_lock'])

    def test_reviewed_single_owner_conversion_preserves_quantity_and_checkout(self):
        state=groups.inspect(self.db,1,self.gid)
        ids={uid:groups.inspect(self.db,uid,self.gid)['member_id'] for uid in (1,2,3)}
        def item(dish,owners,quantity=1):
            return {'selection_id':None,'dish_id':dish,'quantity':quantity,
                    'shares':[{'member_id':ids[uid],'weight':1} for uid in owners]}
        review=basket.propose(self.db,1,self.gid,state['revision'],
                              [item('d1',(2,3),2),item('d4',(1,2,3))],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']
        before=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])
        source=next(i['selection_id'] for i in before['items'] if i['dish_id']=='d1')
        result=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        self.assertEqual(result['status'],'PREPARED',result)
        rid=result['alternatives'][0]['review_id']
        views=[mixed.inspect(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid]) for uid in (1,2,3)]
        self.assertEqual(views[2]['conversions'],[{'selection_id':source,'member_id':ids[3],'dish_id':'d1','quantity':2}])
        self.assertEqual(views[2]['after_personal'],[{'dish_id':'d1','quantity':2,'locked':False}])
        self.assertEqual(sum(v['my_after_paise'] for v in views),views[0]['total_paise'])
        self.assertEqual(basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1]),before)
        for uid in (1,2):mixed.approve(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,rid,bearer_digest=self.digests[3])
        revision=mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['group_revision']
        revision=groups.leave_reviewed(self.db,2,self.gid,revision,bearer_digest=self.digests[2])['group_revision']
        fresh=basket.rereview_current(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['review_id']
        for uid in (1,3):basket.approve(self.db,uid,self.gid,fresh,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,fresh,bearer_digest=self.digests[1])['group_revision']
        from backend import group_fractional_checkout as checkout
        from backend.tests import test_group_checkout_v7 as checkout_fixture
        draft=checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,revision)
        self.assertEqual(checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,
                                          self.gid,draft['checkout_id'],'order')['status'],'COMMITTED')

    def test_conversion_cannot_remove_another_participants_lock(self):
        state=groups.inspect(self.db,1,self.gid)
        ids={uid:groups.inspect(self.db,uid,self.gid)['member_id'] for uid in (1,2,3)}
        def item(dish,owners):
            return {'selection_id':None,'dish_id':dish,'quantity':1,
                    'shares':[{'member_id':ids[uid],'weight':1} for uid in owners]}
        rid=basket.propose(self.db,1,self.gid,state['revision'],[item('d1',(2,3)),item('d4',(1,2,3))],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['group_revision']
        current=basket.inspect_active(self.db,3,self.gid,bearer_digest=self.digests[3])
        selection=next(i['selection_id'] for i in current['items'] if i['dish_id']=='d1')
        revision=basket.set_lock(self.db,3,self.gid,revision,selection,True,bearer_digest=self.digests[3])['group_revision']
        with self.assertRaises(groups.GroupConflict):
            mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        locked=basket.inspect_active(self.db,3,self.gid,bearer_digest=self.digests[3])
        self.assertTrue(next(i['my_lock'] for i in locked['items'] if i['selection_id']==selection))

    def test_conversion_never_transfers_unaffordable_cost(self):
        state=groups.inspect(self.db,1,self.gid)
        ids={uid:groups.inspect(self.db,uid,self.gid)['member_id'] for uid in (1,2,3)}
        def item(dish,owners):
            return {'selection_id':None,'dish_id':dish,'quantity':1,
                    'shares':[{'member_id':ids[uid],'weight':1} for uid in owners]}
        rid=basket.propose(self.db,1,self.gid,state['revision'],[item('d1',(2,3)),item('d4',(1,2,3))],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,rid,bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['group_revision']
        revision=groups.set_budget(self.db,3,self.gid,revision,100,bearer_digest=self.digests[3])['revision']
        result=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        self.assertEqual(result['alternatives'],[])


if __name__=='__main__':unittest.main()
