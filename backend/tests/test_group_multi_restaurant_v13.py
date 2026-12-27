"""Local simulated multi-restaurant groups; no external merchant transactions."""
import copy
import json
import unittest
from backend import collaborative_groups as groups, group_checkout, group_allocation, group_allocation_verifier, group_decision_receipts, commerce
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture


class MultiRestaurantTest(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        with connect(self.db) as db:
            raw=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            catalog=json.loads(raw); second=copy.deepcopy(catalog[0]);second['id']='r2';second['name']='Synthetic second venue'
            second['dishes']=[copy.deepcopy(next(d for d in second['dishes'] if d['id']=='d4'))];second['dishes'][0]['id']='d6'
            catalog.append(second);db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)

    def mode(self):
        state=groups.inspect(self.db,1,self.gid)
        with self.assertRaises(groups.GroupConflict):groups.set_restaurant_policy(self.db,2,self.gid,state['revision'],True)
        groups.set_restaurant_policy(self.db,1,self.gid,state['revision'],True)

    def selections(self,quantity=1):
        for uid,dish in ((1,'d4'),(2,'d6'),(3,'d4')):
            state=groups.inspect(self.db,uid,self.gid)
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':dish,'quantity':quantity,'locked':uid==2}])

    def test_verified_multi_restaurant_checkout_tracking_and_idempotency(self):
        self.mode();self.selections();view=groups.inspect(self.db,1,self.gid)
        self.assertTrue(view['allow_multiple_restaurants'])
        slots=[{'member_id':m['member_id'],'quantity':1,'candidates':[m['items'][0]['dish_id']]} for m in view['members']]
        plan=group_allocation.plan(self.db,1,self.gid,view['revision'],slots)
        self.assertEqual(plan['status'],'FEASIBLE');self.assertEqual(plan['independent_verification'],'VERIFIED')
        self.assertEqual(group_allocation_verifier.verify(self.db,1,self.gid,view['revision'],slots,[s['candidates'][0] for s in slots])['status'],'VERIFIED')
        p=group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,view['revision'])
        self.assertEqual(len(p['snapshot']['restaurant_partitions']),2)
        self.assertEqual(sum(x['subtotal_paise'] for x in p['snapshot']['restaurant_partitions']),p['snapshot']['total_paise'])
        self.assertEqual(group_decision_receipts.inspect(self.db,2,fixture.TOKENS[2],self.gid,p['receipt_id'])['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,2,fixture.TOKENS[2],fixture.SESSION,self.gid,p['checkout_id'],'order')
        out=group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'order')
        self.assertTrue(group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'order')['replayed'])
        tracked=group_checkout.track(self.db,2,self.gid,out['order_id'])
        self.assertEqual(len(tracked['restaurant_orders']),2)
        self.assertEqual(sum(x['subtotal_paise'] for x in tracked['restaurant_orders']),p['snapshot']['total_paise'])
        with connect(self.db) as db:
            placed=db.execute('SELECT placed_at FROM orders WHERE id=?',(out['order_id'],)).fetchone()[0]
            schedules=dict(db.execute('SELECT restaurant_id,step_seconds FROM group_restaurant_lifecycle_v1'))
        self.assertEqual(len(set(schedules.values())),2)
        between=placed + commerce.STEP_SECONDS + min(schedules.values())
        tracked=group_checkout.track(self.db,2,self.gid,out['order_id'],now=between)
        self.assertEqual(tracked['state'],'ACCEPTED')
        self.assertEqual({row['state'] for row in tracked['restaurant_orders']},{'ACCEPTED','PREPARING'})
        self.assertEqual(commerce.track(self.db,1,out['order_id'],now=between)['timeline'],tracked['timeline'])
        completed=group_checkout.track(self.db,2,self.gid,out['order_id'],now=between+600)
        self.assertEqual(completed['state'],'DELIVERED')
        self.assertTrue(all(row['state']=='DELIVERED' for row in completed['restaurant_orders']))
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_partitions_v1').fetchone()[0],2)
            db.execute('UPDATE group_order_partitions_v1 SET child_order_id=? WHERE restaurant_id=?',('synthetic-tampered-child','r2'))
        self.assertEqual(group_checkout.status(self.db,1,self.gid,p['checkout_id'])['status'],'UNKNOWN')
        with connect(self.db) as db:
            db.execute('DELETE FROM group_order_partitions_v1 WHERE restaurant_id=?',('r2',))
        self.assertEqual(group_checkout.status(self.db,1,self.gid,p['checkout_id'])['status'],'UNKNOWN')

    def test_stale_review_and_combined_high_value_approval(self):
        with connect(self.db) as db:db.execute('UPDATE users SET budget=10000')
        view=groups.inspect(self.db,1,self.gid);groups.set_budget(self.db,1,self.gid,view['revision'],1000000,shared=True)
        self.mode();self.selections(4);view=groups.inspect(self.db,1,self.gid)
        p=group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,view['revision'])
        self.assertTrue(p['high_value_approval_required'])
        first=group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'order')
        self.assertEqual(first['status'],'HIGH_VALUE_APPROVAL_REQUIRED')
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'high_value',first['total_paise']-1)
        out=group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'high_value',first['total_paise'])
        self.assertEqual(out['status'],'COMMITTED')

    def test_account_restrictions_and_policy_change_invalidate_reviews(self):
        self.mode();self.selections();view=groups.inspect(self.db,1,self.gid)
        p=group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,view['revision'])
        groups.set_restaurant_policy(self.db,1,self.gid,view['revision'],False)
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'order')
        state=groups.inspect(self.db,1,self.gid);groups.set_restaurant_policy(self.db,1,self.gid,state['revision'],True)
        state=groups.inspect(self.db,1,self.gid)
        p=group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,state['revision'])
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["synthetic-allergen"]',))
        with self.assertRaises(groups.GroupConflict):group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,p['checkout_id'],'order')
