"""Atomic combined personal/shared change with reviewed exact allocations."""
import copy,json,unittest
from unittest.mock import patch
from hashlib import sha256
from backend import collaborative_groups as groups, group_shared_basket as basket, group_mixed_basket as mixed, group_fractional_checkout as checkout
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture

class MixedBasketTests(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        self.digests={u:sha256(fixture.TOKENS[u].encode()).hexdigest() for u in (1,2,3)}
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)
    def start(self,locked=False,shared_locked=False,*,equivalent=(),share_users=None,personal_items=None):
        choices=personal_items if personal_items is not None else [{'dish_id':'d4','quantity':1,'locked':locked}]
        state=groups.inspect(self.db,1,self.gid);groups.select(self.db,1,self.gid,state['revision'],state['selection_revision'],choices)
        state=groups.inspect(self.db,1,self.gid);members=state['members']; ids=[m['member_id'] for m in members]
        owners=ids[:2] if share_users is None else [groups.inspect(self.db,uid,self.gid)['member_id'] for uid in share_users]
        item={'selection_id':None,'dish_id':'d1','quantity':1,'shares':[{'member_id':member,'weight':1} for member in owners]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,allow_equivalent=uid in equivalent,bearer_digest=self.digests[uid])
        result=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1]);active=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])
        if shared_locked:
            with connect(self.db) as db: owner=db.execute('SELECT user_id FROM collaborative_members_v1 WHERE group_id=? AND member_id=?',(self.gid,ids[0])).fetchone()[0]
            locked_result=basket.set_lock(self.db,owner,self.gid,result['group_revision'],active['items'][0]['selection_id'],True,bearer_digest=self.digests[owner])
            result['group_revision']=locked_result['group_revision']
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for original,replacement in (('d4','replacement-personal'),('d1','replacement-shared')):
                dish=next(d for restaurant in catalog for d in restaurant['dishes'] if d['id']==original)
                fresh=copy.deepcopy(dish);fresh['id']=replacement;fresh['name']=replacement;catalog[0]['dishes'].append(fresh)
                if original!='d1' or not shared_locked:dish['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        host=next(m['member_id'] for m in members if m['mine'])
        personal=[{'member_id':m['member_id'],'items':[{'dish_id':'replacement-personal','quantity':1}] if m['member_id']==host else []} for m in members]
        shared=[{'selection_id':active['items'][0]['selection_id'],'dish_id':'replacement-shared','quantity':1,'shares':item['shares']}]
        return result['group_revision'],personal,shared
    def test_review_approval_and_atomic_apply_with_checkout(self):
        revision,personal,shared=self.start()
        review=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        views=[mixed.inspect(self.db,uid,self.gid,review,bearer_digest=self.digests[uid]) for uid in (1,2,3)]
        self.assertEqual(sum(v['my_after_paise'] for v in views),views[0]['total_paise'])
        for view in views:
            for item in view['after_shared']:
                if item['my_share']:
                    self.assertEqual(item['total_weight'],2)
                    self.assertEqual(item['my_share']['weight'],1)
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT dish_id FROM collaborative_selections_v1 WHERE group_id=? AND user_id=1',(self.gid,)).fetchone()[0],'d4')
        for uid in (1,2):mixed.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,review,bearer_digest=self.digests[3])
        result=mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1]);self.assertEqual(result['status'],'APPLIED')
        self.assertTrue(mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])['replayed'])
        preview=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,result['group_revision'])
        order=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')
        self.assertEqual(order['status'],'COMMITTED')
    def test_applied_consent_survives_mixed_repair_only_for_equivalent_participant(self):
        revision,_,_=self.start(equivalent=(1,2,3),share_users=(1,2))
        changed=groups.set_requirements(self.db,2,self.gid,revision,0,{'cuisine':'requested cuisine'},
                                        bearer_digest=self.digests[2])
        revision=changed['revision']
        repairs=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(repairs['status'],'PREPARED')
        review=next((choice['review_id'] for choice in repairs['alternatives']
                     if mixed.inspect(self.db,3,self.gid,choice['review_id'],bearer_digest=self.digests[3])['approval_carried']),None)
        self.assertIsNotNone(review)
        for uid in (1,2):
            view=mixed.inspect(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
            self.assertTrue(view['approval_required'])
        with self.assertRaises(groups.GroupConflict):
            mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        for uid in (1,2):
            mixed.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        self.assertEqual(applied['checkout_authorization'],'NOT_GRANTED')
        preview=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])
        placed=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')
        self.assertEqual(placed['status'],'COMMITTED')
        tracked=checkout.inspect(self.db,3,self.gid,preview['checkout_id'])
        self.assertEqual(tracked['order']['order_id'],placed['order_id'])
        self.assertEqual(tracked['my_subtotal_paise'],0)

    def test_automatic_repairs_compare_verified_cost_and_disruption(self):
        revision,_,_=self.start()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    if dish['id']=='d4':dish['available']=True
                    if dish['id']=='replacement-personal':dish['price_paise']=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED')
        self.assertEqual(result['ranking'],'CONTINUITY_WITH_BOUNDED_TRADEOFF')
        self.assertGreater(result['verified_combinations'],0)
        self.assertTrue(any(x['nondominated_among_checked'] for x in result['alternatives']))
        for option in result['alternatives']:
            if option['nondominated_among_checked']:
                points=[(other['changed_personal']+other['changed_shared'],other['total_paise']) for other in result['alternatives']]
                point=(option['changed_personal']+option['changed_shared'],option['total_paise'])
                self.assertFalse(any(other!=point and all(a<=b for a,b in zip(other,point)) for other in points))
            self.assertEqual(option['checkout_authorization'],'NOT_GRANTED')
            view=mixed.inspect(self.db,1,self.gid,option['review_id'],bearer_digest=self.digests[1])
            self.assertEqual(view['total_paise'],option['total_paise'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT dish_id FROM collaborative_selections_v1 WHERE group_id=? AND user_id=1',(self.gid,)).fetchone()[0],'d4')
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_locked_personal_selection_cannot_be_changed(self):
        revision,personal,shared=self.start(locked=True)
        with self.assertRaises(groups.GroupConflict):mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])

    def test_locked_shared_dish_weight_and_cost_cannot_change(self):
        revision,personal,shared=self.start(shared_locked=True)
        original={**shared[0],'dish_id':'d1'}
        changed_weights={**original,'shares':[dict(s) for s in original['shares']]}
        changed_weights['shares'][0]['weight']=2
        for item in (shared[0],changed_weights,{**original,'quantity':2}):
            with self.subTest(item=item):
                with self.assertRaises(groups.GroupConflict):mixed.propose(self.db,1,self.gid,revision,personal,[item],bearer_digest=self.digests[1])

    def test_approval_can_be_revoked_before_apply(self):
        revision,personal,shared=self.start()
        review=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):mixed.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        self.assertEqual(mixed.revoke_approval(self.db,2,self.gid,review,bearer_digest=self.digests[2])['status'],'REVOKED')
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        self.assertTrue(mixed.inspect(self.db,2,self.gid,review,bearer_digest=self.digests[2])['approval_required'])

    def test_identical_review_reuses_existing_approval_and_revocation(self):
        revision,personal,shared=self.start()
        first=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        mixed.approve(self.db,2,self.gid,first,bearer_digest=self.digests[2])
        second=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        self.assertEqual(first,second)
        self.assertFalse(mixed.inspect(self.db,2,self.gid,second,bearer_digest=self.digests[2])['approval_required'])
        mixed.revoke_approval(self.db,2,self.gid,second,bearer_digest=self.digests[2])
        self.assertTrue(mixed.inspect(self.db,2,self.gid,first,bearer_digest=self.digests[2])['approval_required'])
        mixed.approve(self.db,2,self.gid,first,allow_equivalent=True,bearer_digest=self.digests[2])
        altered=[{**entry,'shares':[dict(share) for share in entry['shares']]} for entry in shared]
        altered[0]['shares'][0]['weight']=2
        changed=mixed.propose(self.db,1,self.gid,revision,personal,altered,bearer_digest=self.digests[1])['review_id']
        self.assertNotEqual(first,changed)
        self.assertTrue(mixed.inspect(self.db,2,self.gid,changed,bearer_digest=self.digests[2])['approval_required'])

    def test_changed_catalog_or_group_stales_review(self):
        revision,personal,shared=self.start()
        review=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='replacement-shared')['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with self.assertRaises(groups.GroupConflict):mixed.approve(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT dish_id FROM collaborative_selections_v1 WHERE group_id=? AND user_id=1',(self.gid,)).fetchone()[0],'d4')

    def test_failed_apply_rolls_back_all_mutations(self):
        revision,personal,shared=self.start()
        review=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):mixed.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        original=basket.capture;calls=[]
        def fail_after_write(*args,**kwargs):
            calls.append(1)
            if len(calls)==2:raise groups.GroupConflict('Synthetic failure after writes')
            return original(*args,**kwargs)
        with patch.object(basket,'capture',side_effect=fail_after_write):
            with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        self.assertEqual(len(calls),2)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT dish_id FROM collaborative_selections_v1 WHERE group_id=? AND user_id=1',(self.gid,)).fetchone()[0],'d4')
            self.assertEqual(db.execute('SELECT state FROM group_mixed_reviews_v1 WHERE review_id=?',(review,)).fetchone()[0],'PREPARED')
            self.assertEqual(db.execute('SELECT revision FROM collaborative_groups_v1 WHERE group_id=?',(self.gid,)).fetchone()[0],revision)

    def test_missing_original_approvals_or_source_prevent_checkout(self):
        revision,personal,shared=self.start()
        review=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):mixed.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        result=mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        with connect(self.db) as db:db.execute('DELETE FROM group_mixed_approvals_v1 WHERE review_id=? AND user_id=2',(review,))
        with self.assertRaises(groups.GroupConflict):checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,result['group_revision'])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        with connect(self.db) as db:
            db.execute('DELETE FROM group_mixed_approvals_v1 WHERE review_id=?',(review,))
            db.execute('DELETE FROM group_mixed_reviews_v1 WHERE review_id=?',(review,))
        with self.assertRaises(groups.GroupConflict):checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,result['group_revision'])

    def test_replay_after_group_changes_requires_reconciliation(self):
        revision,personal,shared=self.start()
        review=mixed.propose(self.db,1,self.gid,revision,personal,shared,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):mixed.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        result=mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        groups.set_budget(self.db,1,self.gid,result['group_revision'],100000,shared=True,bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
