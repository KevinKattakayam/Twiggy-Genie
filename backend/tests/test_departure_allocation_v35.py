"""Departure discovers and reviews whole-basket reallocations."""
import json
import unittest

from backend import collaborative_groups as groups, group_mixed_basket as mixed
from backend import group_shared_basket as basket
from backend.dev_api import connect
from backend.tests import test_group_mixed_basket_v33 as fixture


class DepartureAllocationTest(unittest.TestCase):
    setUp = fixture.MixedBasketTests.setUp
    tearDown = fixture.MixedBasketTests.tearDown

    def _activate(self, owners, *, equivalent=()):
        state=groups.inspect(self.db,1,self.gid)
        by_user={uid:groups.inspect(self.db,uid,self.gid)['member_id'] for uid in (1,2,3)}
        item={'selection_id':None,'dish_id':'d1','quantity':1,
              'shares':[{'member_id':by_user[uid],'weight':1} for uid in owners]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):
            basket.approve(self.db,uid,self.gid,review,allow_equivalent=uid in equivalent,
                           bearer_digest=self.digests[uid])
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']
        return revision,basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])['items'][0]['selection_id']

    def test_join_preserves_only_opted_in_equivalent_consent_through_checkout(self):
        from backend import group_fractional_checkout as checkout
        from backend.tests import test_group_checkout_v7 as checkout_fixture
        revision,selection_id=self._activate((1,2),equivalent=(1,2))
        with connect(self.db) as db:
            newcomer=db.execute("INSERT INTO users(diet,allergens,city,budget) VALUES('veg','[]','Pune',1000)").lastrowid
        invite=groups.invite(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        joined=groups.join(self.db,newcomer,invite['token'])
        revision=joined['revision']
        review=basket.rereview_current(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2):
            self.assertFalse(basket.inspect(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])['approval_required'])
        self.assertTrue(basket.inspect(self.db,3,self.gid,review,bearer_digest=self.digests[3])['approval_required'])
        self.assertTrue(basket.inspect(self.db,newcomer,self.gid,review)['approval_required'])
        with self.assertRaises(groups.GroupConflict):
            basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        basket.approve(self.db,3,self.gid,review,allow_equivalent=True,bearer_digest=self.digests[3])
        basket.approve(self.db,newcomer,self.gid,review)
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']

        def allocate(revision,dish,owner):
            ids=[groups.inspect(self.db,uid,self.gid)['member_id'] for uid in (1,owner)]
            return basket.propose(self.db,1,self.gid,revision,[{
                'selection_id':selection_id,'dish_id':dish,'quantity':1,
                'shares':[{'member_id':member,'weight':1} for member in ids],
            }],bearer_digest=self.digests[1])['review_id']

        review=allocate(revision,'d1',newcomer)
        for uid in (1,3):
            self.assertFalse(basket.inspect(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])['approval_required'])
        for uid in (2,newcomer):
            token=self.digests.get(uid)
            self.assertTrue(basket.inspect(self.db,uid,self.gid,review,bearer_digest=token)['approval_required'])
            basket.approve(self.db,uid,self.gid,review,allow_equivalent=True,bearer_digest=token)
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']

        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            venue=next(venue for venue in catalog if any(d['id']=='d1' for d in venue['dishes']))
            original=next(d for d in venue['dishes'] if d['id']=='d1')
            venue['dishes'].append({**original,'id':'alternate-grain','name':'Alternate grain'})
            original['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        source_review=review
        repaired=basket.repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        review=repaired['alternatives'][0]['review_id']
        for uid in (2,3):
            self.assertFalse(basket.inspect(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])['approval_required'])
        from backend import group_shared_dishes
        group_shared_dishes.revoke_approval(self.db,3,self.gid,source_review,bearer_digest=self.digests[3])
        self.assertTrue(basket.inspect(self.db,3,self.gid,review,bearer_digest=self.digests[3])['approval_required'])
        self.assertFalse(basket.inspect(self.db,2,self.gid,review,bearer_digest=self.digests[2])['approval_required'])
        basket.approve(self.db,3,self.gid,review,allow_equivalent=True,bearer_digest=self.digests[3])
        with self.assertRaises(groups.GroupConflict):
            basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        for uid in (1,newcomer):
            token=self.digests.get(uid)
            self.assertTrue(basket.inspect(self.db,uid,self.gid,review,bearer_digest=token)['approval_required'])
            basket.approve(self.db,uid,self.gid,review,allow_equivalent=True,bearer_digest=token)
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']
        replacement=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])['items'][0]['dish_id']
        self.assertNotEqual(replacement,'d1')
        revision=groups.leave_reviewed(self.db,2,self.gid,revision,bearer_digest=self.digests[2])['group_revision']
        post_departure=basket.rereview_current(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['review_id']
        self.assertTrue(basket.inspect(self.db,1,self.gid,post_departure,bearer_digest=self.digests[1])['all_approved'])
        revision=basket.apply(self.db,1,self.gid,post_departure,bearer_digest=self.digests[1])['group_revision']

        review=allocate(revision,replacement,3)
        self.assertFalse(basket.inspect(self.db,1,self.gid,review,bearer_digest=self.digests[1])['approval_required'])
        with self.assertRaises(groups.GroupConflict):
            basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        for uid in (3,newcomer):
            token=self.digests.get(uid)
            self.assertTrue(basket.inspect(self.db,uid,self.gid,review,bearer_digest=token)['approval_required'])
            basket.approve(self.db,uid,self.gid,review,bearer_digest=token)
        revision=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']
        draft=checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,revision)
        result=checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,
                                self.gid,draft['checkout_id'],'order')
        self.assertEqual(result['status'],'COMMITTED')
        tracked=checkout.inspect(self.db,newcomer,self.gid,draft['checkout_id'])
        self.assertEqual(tracked['order']['order_id'],result['order_id'])
        self.assertEqual(tracked['my_subtotal_paise'],0)

    def _individual_after_departure(self):
        revision,_=self._activate((2,3))
        proposal=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])['alternatives'][0]['review_id']
        for uid in (1,2,3):mixed.approve(self.db,uid,self.gid,proposal,bearer_digest=self.digests[uid])
        revision=mixed.apply(self.db,1,self.gid,proposal,bearer_digest=self.digests[1])['group_revision']
        revision=groups.leave_reviewed(self.db,2,self.gid,revision,bearer_digest=self.digests[2])['group_revision']
        review=basket.rereview_current(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['review_id']
        for uid in (1,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        return basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['group_revision']

    def test_individual_only_repair_obeys_changed_allergen_and_unanimous_approval(self):
        from backend import group_fractional_checkout as checkout
        from backend.tests import test_group_checkout_v7 as checkout_fixture
        revision=self._individual_after_departure()
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=3',(json.dumps(['milk']),))
        with self.assertRaises(groups.GroupConflict):checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,revision)
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED',result)
        rid=result['alternatives'][0]['review_id']
        view=mixed.inspect(self.db,3,self.gid,rid,bearer_digest=self.digests[3])
        self.assertEqual(view['after_shared'],[])
        self.assertEqual([item['dish_id'] for item in view['before_personal']],['d1'])
        self.assertEqual(len(view['after_personal']),1)
        replacement=view['after_personal'][0]['dish_id']
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
        selected=next(dish for restaurant in catalog for dish in restaurant['dishes'] if dish['id']==replacement)
        self.assertNotIn('milk',selected['allergens'])
        current=groups.inspect(self.db,3,self.gid)
        self.assertEqual(next(member for member in current['members'] if member['mine'])['items'],
                         [{'dish_id':'d1','quantity':1,'locked':False}])
        mixed.approve(self.db,1,self.gid,rid,bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,rid,bearer_digest=self.digests[3])
        revision=mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['group_revision']
        self.assertEqual(checkout.preview(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,revision)['snapshot']['items'][0]['dish_id'],replacement)

    def test_individual_only_repair_never_replaces_locked_selection(self):
        revision=self._individual_after_departure();state=groups.inspect(self.db,3,self.gid)
        revision=groups.select(self.db,3,self.gid,revision,state['selection_revision'],
            [{'dish_id':'d1','quantity':1,'locked':True}],bearer_digest=self.digests[3])['revision']
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=3',(json.dumps(['milk']),))
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        self.assertFalse(result.get('alternatives'))
        state=groups.inspect(self.db,3,self.gid)
        self.assertEqual(next(member for member in state['members'] if member['mine'])['items'],
                         [{'dish_id':'d1','quantity':1,'locked':True}])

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
        mixed.approve(self.db,1,self.gid,rid,allow_equivalent=True,bearer_digest=self.digests[1])
        mixed.approve(self.db,2,self.gid,rid,bearer_digest=self.digests[2])
        regenerated=mixed.departure_repair(self.db,2,self.gid,revision,bearer_digest=self.digests[2])
        self.assertEqual(regenerated['alternatives'][0]['review_id'],rid)
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,rid,allow_equivalent=True,bearer_digest=self.digests[3])
        revision=mixed.apply(self.db,1,self.gid,rid,bearer_digest=self.digests[1])['group_revision']
        revision=groups.leave_reviewed(self.db,2,self.gid,revision,bearer_digest=self.digests[2])['group_revision']
        fresh=basket.rereview_current(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['review_id']
        self.assertFalse(basket.inspect(self.db,1,self.gid,fresh,bearer_digest=self.digests[1])['approval_required'])
        self.assertTrue(basket.inspect(self.db,3,self.gid,fresh,bearer_digest=self.digests[3])['approval_required'])
        with self.assertRaises(groups.GroupConflict):
            basket.apply(self.db,1,self.gid,fresh,bearer_digest=self.digests[1])
        basket.approve(self.db,3,self.gid,fresh,bearer_digest=self.digests[3])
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
        member=groups.inspect(self.db,2,self.gid,bearer_digest=self.digests[2])['member_id']
        with self.assertRaises(groups.GroupConflict):
            mixed.departure_repair(self.db,1,self.gid,revision,target_member_id=member,bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):
            groups.remove_member(self.db,1,self.gid,member,revision,bearer_digest=self.digests[1])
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
