from hashlib import sha256
import unittest
from backend import collaborative_groups as groups, group_shared_basket as basket, group_fractional_checkout as checkout
from backend.tests import test_group_checkout_v7 as fixture

class BasketTests(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        self.digests={uid:sha256(fixture.TOKENS[uid].encode()).hexdigest() for uid in (1,2,3)}
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)
    def test_auto_repair_proposes_cost_weight_adjustments_for_unanimous_review(self):
        import json
        from backend.dev_api import connect
        state=groups.inspect(self.db,1,self.gid)
        host=next(m['member_id'] for m in state['members'] if m['mine'])
        other=next(m['member_id'] for m in state['members'] if not m['mine'])
        item={'selection_id':None,'dish_id':'d4','quantity':1,
              'shares':[{'member_id':host,'weight':1},{'member_id':other,'weight':1}]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        with connect(self.db) as db:
            db.execute('UPDATE users SET budget=70 WHERE id=1')
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    if dish['id']!='d4':dish['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=basket.repair(self.db,1,self.gid,applied['group_revision'],bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED',result)
        self.assertEqual(result['changed_selections'],0)
        self.assertEqual(result['changed_allocations'],1)
        proposed=result['review_id']
        views=[basket.inspect(self.db,uid,self.gid,proposed,bearer_digest=self.digests[uid]) for uid in (1,2,3)]
        old=views[0]['previous_items'][0]['my_share']['cost_paise']
        new=views[0]['items'][0]['my_share']['cost_paise']
        self.assertEqual((old,new),(10000,6667))
        shares=[v['items'][0]['my_share']['cost_paise'] for v in views if v['items'][0]['my_share']]
        self.assertEqual(sorted(shares),[6667,13333])
        with self.assertRaises(groups.GroupConflict):basket.apply(self.db,1,self.gid,proposed,bearer_digest=self.digests[1])
        with connect(self.db) as db:
            current=json.loads(db.execute('SELECT quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(self.gid,)).fetchone()[0])
        self.assertEqual(sorted(s['cost_paise'] for s in current['items'][0]['shares']),[10000,10000])
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,proposed,bearer_digest=self.digests[uid])
        self.assertEqual(basket.apply(self.db,1,self.gid,proposed,bearer_digest=self.digests[1])['status'],'APPLIED')

    def test_auto_allocation_repair_cannot_change_locked_selection(self):
        from backend.dev_api import connect
        state=groups.inspect(self.db,1,self.gid)
        host=next(m['member_id'] for m in state['members'] if m['mine'])
        other=next(m['member_id'] for m in state['members'] if not m['mine'])
        item={'selection_id':None,'dish_id':'d4','quantity':1,
              'shares':[{'member_id':host,'weight':1},{'member_id':other,'weight':1}]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        selection=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])['items'][0]['selection_id']
        locked=basket.set_lock(self.db,1,self.gid,applied['group_revision'],selection,True,bearer_digest=self.digests[1])
        with connect(self.db) as db:db.execute('UPDATE users SET budget=70 WHERE id=1')
        result=basket.repair(self.db,1,self.gid,locked['group_revision'],bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        self.assertNotIn('review_id',result)

    def test_auto_repair_never_changes_a_locked_unavailable_dish(self):
        import json
        from backend.dev_api import connect
        state=groups.inspect(self.db,1,self.gid);members=[m['member_id'] for m in state['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':3}]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        current=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        selected=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])['items'][0]
        owner=next(uid for uid in (1,2,3) if basket.inspect_active(self.db,uid,self.gid,bearer_digest=self.digests[uid])['items'][0]['my_share'])
        locked=basket.set_lock(self.db,owner,self.gid,current['group_revision'],selected['selection_id'],True,bearer_digest=self.digests[owner])
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=basket.repair(self.db,1,self.gid,locked['group_revision'],bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION');self.assertNotIn('review_id',result)
        with self.assertRaises(groups.GroupConflict):basket.repair(self.db,2,self.gid,locked['group_revision'],bearer_digest=self.digests[2])

    def test_auto_repair_reports_truncated_search_as_unresolved(self):
        import copy,json
        from unittest.mock import patch
        from backend.dev_api import connect
        from backend import group_shared_dishes
        state=groups.inspect(self.db,1,self.gid);members=[m['member_id'] for m in state['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':2}]}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            template=next(d for r in catalog for d in r['dishes'] if d['id']=='d4')
            for i in range(520):
                extra=copy.deepcopy(template);extra['id']='unfamiliar-'+str(i);catalog[0]['dishes'].append(extra)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with patch.object(group_shared_dishes,'_quote_in_transaction',return_value={'status':'INVALID'}):
            result=basket.repair(self.db,1,self.gid,applied['group_revision'],bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION');self.assertFalse(result['search_complete'])
        self.assertNotIn('review_id',result)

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
        with self.assertRaises(groups.GroupConflict):
            groups.remove_member(self.db,1,self.gid,removed,applied['group_revision'],bearer_digest=self.digests[1])
        selected=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1])['items'][0]
        repaired={**item,'selection_id':selected['selection_id'],
                  'shares':[share for share in shares if share['member_id']!=removed]}
        review=basket.propose(self.db,1,self.gid,applied['group_revision'],[repaired],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        repaired_state=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        groups.remove_member(self.db,1,self.gid,removed,repaired_state['group_revision'],bearer_digest=self.digests[1])
        state=groups.inspect(self.db,1,self.gid)
        review=basket.propose(self.db,1,self.gid,state['revision'],[repaired],bearer_digest=self.digests[1])['review_id']
        self.assertTrue(review)

    def test_participant_lock_binds_selection_cost_and_checkout_review(self):
        from backend import group_shared_dishes as shared
        from backend.dev_api import connect
        import json
        state=groups.inspect(self.db,1,self.gid);member2=next(m['member_id'] for m in groups.inspect(self.db,2,self.gid)['members'] if m['mine'])
        shares=[{'member_id':m['member_id'],'weight':i+1} for i,m in enumerate(state['members'])]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':shares}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        selected=basket.inspect_active(self.db,2,self.gid,bearer_digest=self.digests[2])['items'][0]
        lock=basket.set_lock(self.db,2,self.gid,applied['group_revision'],selected['selection_id'],True,bearer_digest=self.digests[2])
        revision=lock['group_revision'];self.assertEqual(lock['status'],'LOCKED')
        self.assertEqual(basket.inspect_active(self.db,2,self.gid,bearer_digest=self.digests[2])['status'],'STALE')
        locked_item={**item,'selection_id':selected['selection_id']}
        with self.assertRaises(groups.GroupConflict):basket.propose(self.db,1,self.gid,revision,[{**locked_item,'quantity':2}],bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):shared.remove_fractional(self.db,1,self.gid,revision,applied['basket_id'],bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):groups.remove_member(self.db,1,self.gid,member2,revision,bearer_digest=self.digests[1])
        other=basket.set_lock(self.db,3,self.gid,revision,selected['selection_id'],False,bearer_digest=self.digests[3])
        self.assertEqual(other['status'],'UNCHANGED')
        review=basket.propose(self.db,1,self.gid,revision,[locked_item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        reapplied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        draft=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,reapplied['group_revision'])
        with connect(self.db) as db:
            evidence=json.loads(db.execute('SELECT evidence FROM group_fractional_checkouts_v1 WHERE checkout_id=?',(draft['checkout_id'],)).fetchone()[0])
        self.assertTrue(checkout.verify(evidence))
        evidence['locks'][0]['cost_paise']+=1
        self.assertFalse(checkout.verify(evidence))
        self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')['status'],'COMMITTED')
        receipt=checkout.inspect(self.db,2,self.gid,draft['checkout_id'],bearer_digest=self.digests[2])
        self.assertTrue(receipt['my_shared_shares'][0]['locked_by_me'])

    def test_locked_share_can_be_unlocked_after_catalog_change(self):
        from backend.dev_api import connect
        import json
        state=groups.inspect(self.db,1,self.gid);shares=[{'member_id':m['member_id'],'weight':1} for m in state['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':shares}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        ident=basket.inspect_active(self.db,2,self.gid,bearer_digest=self.digests[2])['items'][0]['selection_id']
        locked=basket.set_lock(self.db,2,self.gid,applied['group_revision'],ident,True,bearer_digest=self.digests[2])
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']+=3
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,sort_keys=True,separators=(',',':')),))
        with self.assertRaises(groups.GroupConflict):basket.propose(self.db,1,self.gid,locked['group_revision'],[{**item,'selection_id':ident}],bearer_digest=self.digests[1])
        unlocked=basket.set_lock(self.db,2,self.gid,locked['group_revision'],ident,False,bearer_digest=self.digests[2])
        self.assertEqual(unlocked['status'],'UNLOCKED')
        self.assertEqual(basket.propose(self.db,1,self.gid,unlocked['group_revision'],[{**item,'selection_id':ident}],bearer_digest=self.digests[1])['status'],'PREPARED')

    def test_new_lock_invalidates_an_existing_checkout_preview(self):
        state=groups.inspect(self.db,1,self.gid);shares=[{'member_id':m['member_id'],'weight':1} for m in state['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':shares}
        review=basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        draft=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])
        ident=basket.inspect_active(self.db,2,self.gid,bearer_digest=self.digests[2])['items'][0]['selection_id']
        basket.set_lock(self.db,2,self.gid,applied['group_revision'],ident,True,bearer_digest=self.digests[2])
        with self.assertRaises(groups.GroupConflict):checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')

    def test_voluntary_departure_requires_review_then_fresh_checkout(self):
        state=groups.inspect(self.db,2,self.gid)
        departing=next(m['member_id'] for m in state['members'] if m['mine'])
        others=[m['member_id'] for m in state['members'] if not m['mine']]
        groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}],bearer_digest=self.digests[2])
        state=groups.inspect(self.db,1,self.gid)
        items=[{'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':others[0],'weight':1},{'member_id':departing,'weight':3},{'member_id':others[1],'weight':7}]},
               {'selection_id':None,'dish_id':'d1','quantity':1,'shares':[{'member_id':others[0],'weight':2},{'member_id':others[1],'weight':5}]}]
        review=basket.propose(self.db,1,self.gid,state['revision'],items,bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        applied=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        active=basket.inspect_active(self.db,1,self.gid,bearer_digest=self.digests[1]);ids={i['dish_id']:i['selection_id'] for i in active['items']}
        with self.assertRaises(groups.GroupConflict):groups.leave_reviewed(self.db,2,self.gid,applied['group_revision'],bearer_digest=self.digests[2])
        mine=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,mine['revision'],mine['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}],bearer_digest=self.digests[2])
        mine=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,mine['revision'],mine['selection_revision'],[],bearer_digest=self.digests[2])
        state=groups.inspect(self.db,1,self.gid)
        repaired=[{**items[0],'selection_id':ids['d4'],'shares':[{'member_id':others[0],'weight':1},{'member_id':others[1],'weight':7}]},
                  {**items[1],'selection_id':ids['d1']}]
        review=basket.propose(self.db,1,self.gid,state['revision'],repaired,bearer_digest=self.digests[1])['review_id']
        basket.approve(self.db,1,self.gid,review,bearer_digest=self.digests[1]);basket.approve(self.db,3,self.gid,review,bearer_digest=self.digests[3])
        with self.assertRaises(groups.GroupConflict):basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        basket.approve(self.db,2,self.gid,review,bearer_digest=self.digests[2])
        repaired_state=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        draft=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,repaired_state['group_revision'])
        left=groups.leave_reviewed(self.db,2,self.gid,repaired_state['group_revision'],bearer_digest=self.digests[2])
        self.assertEqual(left['status'],'LEFT')
        with self.assertRaises(groups.GroupConflict):checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')
        with self.assertRaises(groups.GroupConflict):groups.inspect(self.db,2,self.gid,bearer_digest=self.digests[2])
        review=basket.propose(self.db,1,self.gid,left['group_revision'],repaired,bearer_digest=self.digests[1])['review_id']
        for uid in (1,3):basket.approve(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        current=basket.apply(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        fresh=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,current['group_revision'])
        self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,fresh['checkout_id'],'order')['status'],'COMMITTED')
        receipts=[checkout.inspect(self.db,uid,self.gid,fresh['checkout_id'],bearer_digest=self.digests[uid]) for uid in (1,3)]
        self.assertEqual(sum(r['my_subtotal_paise'] for r in receipts),fresh['snapshot']['total_paise'])
        with self.assertRaises(groups.GroupConflict):checkout.inspect(self.db,2,self.gid,fresh['checkout_id'],bearer_digest=self.digests[2])

    def test_host_cannot_remove_a_participant_with_a_locked_personal_selection(self):
        mine=groups.inspect(self.db,2,self.gid);member=next(m['member_id'] for m in mine['members'] if m['mine'])
        groups.select(self.db,2,self.gid,mine['revision'],mine['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}],bearer_digest=self.digests[2])
        state=groups.inspect(self.db,1,self.gid)
        with self.assertRaises(groups.GroupConflict):groups.remove_member(self.db,1,self.gid,member,state['revision'],bearer_digest=self.digests[1])
        mine=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,mine['revision'],mine['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':False}],bearer_digest=self.digests[2])
        state=groups.inspect(self.db,1,self.gid)
        groups.remove_member(self.db,1,self.gid,member,state['revision'],bearer_digest=self.digests[1])
if __name__=='__main__':unittest.main()
