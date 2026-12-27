from hashlib import sha256
import unittest
from backend import collaborative_groups as groups, group_shared_basket as basket, group_fractional_checkout as checkout
from backend.tests import test_group_checkout_v7 as fixture

class BasketTests(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        self.digests={uid:sha256(fixture.TOKENS[uid].encode()).hexdigest() for uid in (1,2,3)}
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)
    def test_two_shared_dishes_and_personal_checkout(self):
        state=groups.inspect(self.db,1,self.gid)
        groups.select(self.db,1,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        state=groups.inspect(self.db,1,self.gid);m=[x['member_id'] for x in state['members']]
        items=[{'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':m[0],'weight':1},{'member_id':m[1],'weight':2}]},
               {'selection_id':None,'dish_id':'d1','quantity':1,'shares':[{'member_id':m[1],'weight':3},{'member_id':m[2],'weight':7}]}]
        proposal=basket.propose(self.db,1,self.gid,state['revision'],items,bearer_digest=self.digests[1]);review=proposal['review_id']
        participant_view=basket.inspect(self.db,2,self.gid,review,bearer_digest=self.digests[2])
        self.assertEqual(participant_view['personal_items'],[{'dish_id':'d4','quantity':1,'subtotal_paise':20000}])
        with self.assertRaises(groups.GroupConflict):basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        self.assertTrue(basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['replayed'])
        draft=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])
        self.assertEqual(draft['snapshot']['total_paise'],64900)
        self.assertEqual(sum(i['quantity'] for i in draft['snapshot']['items']),3)
        placed=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')
        self.assertEqual(placed['status'],'COMMITTED')
        receipts=[checkout.inspect(self.db,u,self.gid,draft['checkout_id'],bearer_digest=self.digests[u]) for u in (1,2,3)]
        self.assertEqual(sum(r['my_subtotal_paise'] for r in receipts),64900)
        self.assertEqual(sum(len(r['my_shared_shares']) for r in receipts),4)

    def test_combined_budget_and_stale_approval_fail_closed(self):
        from backend.dev_api import connect
        state=groups.inspect(self.db,1,self.gid);members=[x['member_id'] for x in state['members']]
        shares=[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':1}]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':shares}
        with connect(self.db) as db:db.execute('UPDATE users SET budget=150 WHERE id IN (1,2,3)')
        with self.assertRaises(groups.GroupConflict):basket.propose(self.db,1,self.gid,state['revision'],[item,item],bearer_digest=self.digests[1])
        with connect(self.db) as db:db.execute('UPDATE users SET budget=1000 WHERE id IN (1,2,3)')
        review=basket.propose(self.db,1,self.gid,state['revision'],[item,item],bearer_digest=self.digests[1])['review_id']
        basket.approve(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
        with self.assertRaises(groups.GroupConflict):basket.approve(self.db,2,self.gid,review,bearer_digest=self.digests[2])
        with self.assertRaises(groups.GroupConflict):basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])

    def test_combined_high_value_requires_exact_separate_approval(self):
        from backend.dev_api import connect
        import json
        with connect(self.db) as db:
            db.execute('UPDATE users SET budget=10000')
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']=110001
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        state=groups.inspect(self.db,1,self.gid);groups.set_budget(self.db,1,self.gid,state['revision'],1000000,shared=True)
        state=groups.inspect(self.db,1,self.gid);members=[x['member_id'] for x in state['members']]
        shares=[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':2}]
        items=[{'selection_id':None,'dish_id':'d4','quantity':1,'shares':shares} for _ in range(2)]
        review=basket.propose(self.db,1,self.gid,state['revision'],items,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        draft=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])
        step=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')
        self.assertEqual(step['status'],'HIGH_VALUE_APPROVAL_REQUIRED')
        with self.assertRaises(groups.GroupConflict):checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'high_value',step['total_paise']-1)
        placed=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'high_value',step['total_paise'])
        self.assertEqual(placed['status'],'COMMITTED')

    def test_former_participant_cannot_have_cost_silently_redistributed(self):
        state=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':1} for m in state['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':shares}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        removed=next(member['member_id'] for member in state['members'] if not member['mine'])
        groups.remove_member(self.db,1,self.gid,removed,applied['group_revision'],bearer_digest=self.digests[1])
        state=groups.inspect(self.db,1,self.gid)
        item['shares']=[{'member_id':member['member_id'],'weight':1} for member in state['members']]
        with self.assertRaises(groups.GroupConflict):basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])
if __name__=='__main__':unittest.main()
