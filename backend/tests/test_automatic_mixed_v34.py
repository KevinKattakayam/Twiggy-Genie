"""Automatic mixed repair creates reviewed, independently verified alternatives."""
import asyncio
import json
import copy
from hashlib import sha256
import threading
import unittest
from unittest.mock import patch
from backend import collaborative_groups as groups, group_mixed_basket as mixed, group_fractional_checkout as checkout
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture, test_group_mixed_basket_v33 as mixed_fixture


class AutomaticMixedRepairTest(unittest.TestCase):
    setUp=mixed_fixture.MixedBasketTests.setUp
    tearDown=mixed_fixture.MixedBasketTests.tearDown
    start=mixed_fixture.MixedBasketTests.start

    def test_missing_venue_identity_is_not_a_continuity_match(self):
        original=({}, {'id':'old','kind':'unknown'})
        candidate=({}, {'id':'new','kind':'unknown'})
        self.assertEqual(mixed._repair_candidate_order(original,candidate)[:3],(1,1,1))

    def test_two_disruptions_produce_reviewed_alternatives_and_checkout(self):
        revision,_,_=self.start()
        found=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(found['status'],'PREPARED',found)
        self.assertGreaterEqual(len(found['alternatives']),2)
        self.assertFalse(found['search_complete'])  # More alternatives may exist beyond the returned limit.
        selected=found['alternatives'][0];self.assertEqual((selected['changed_personal'],selected['changed_shared']),(1,1))
        views=[mixed.inspect(self.db,uid,self.gid,selected['review_id'],bearer_digest=self.digests[uid]) for uid in (1,2,3)]
        self.assertEqual(sum(view['my_after_paise'] for view in views),selected['total_paise'])
        self.assertEqual(views[0]['before_shared'][0]['quantity'],views[0]['after_shared'][0]['quantity'])
        for view in views:
            before=view['before_shared'][0]['my_share'];after=view['after_shared'][0]['my_share']
            self.assertEqual(before['weight'] if before else None,after['weight'] if after else None)
        for uid in (1,2):mixed.approve(self.db,uid,self.gid,selected['review_id'],bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,self.gid,selected['review_id'],bearer_digest=self.digests[1])
        mixed.approve(self.db,3,self.gid,selected['review_id'],bearer_digest=self.digests[3])
        applied=mixed.apply(self.db,1,self.gid,selected['review_id'],bearer_digest=self.digests[1])
        preview=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])
        self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')['status'],'COMMITTED')

    def test_locked_disrupted_personal_selection_is_not_replaced(self):
        revision,_,_=self.start(locked=True)
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        self.assertFalse(result.get('alternatives'))

    def test_price_only_change_gets_fresh_review_before_checkout(self):
        revision,_,_=self.start(share_users=(2,3))
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for venue in catalog:
                for dish in venue['dishes']:
                    if dish['id'] in {'d1','d4'}:dish['available']=True
                    if dish['id']=='d1':dish['price_paise']+=7
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        review=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])['alternatives'][0]
        self.assertEqual(review['review_reason'],'updated_price_or_evidence')
        self.assertEqual(review['changed_purchased_units'],0)
        self.assertEqual(review['total_paise']-review['previous_review_total_paise'],7)
        for uid in (2,3):
            detail=mixed.inspect(self.db,uid,self.gid,review['review_id'],bearer_digest=self.digests[uid])
            self.assertTrue(detail['approval_required'])
        with self.assertRaises(groups.GroupConflict):
            mixed.apply(self.db,1,self.gid,review['review_id'],bearer_digest=self.digests[1])

    def test_repair_combines_unlocked_quantities_without_changing_other_participants_shares(self):
        revision,_,_=self.start(share_users=(2,3),personal_items=[
            {'dish_id':'d1','quantity':1,'locked':False},{'dish_id':'d4','quantity':1,'locked':False}])
        revision=groups.set_requirements(self.db,1,self.gid,revision,0,{'quantity':2},
                                         bearer_digest=self.digests[1])['revision']
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for venue in catalog:
                for dish in venue['dishes']:dish['available']=dish['id']=='d1'
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED',result)
        review_id=result['alternatives'][0]['review_id']
        details=mixed.inspect(self.db,1,self.gid,review_id,bearer_digest=self.digests[1])
        self.assertEqual(details['after_personal'],[{'dish_id':'d1','quantity':2,'locked':False}])
        self.assertEqual(details['before_shared'],details['after_shared'])
        for uid in (1,2,3):
            mixed.approve(self.db,uid,self.gid,review_id,bearer_digest=self.digests[uid])
        applied=mixed.apply(self.db,1,self.gid,review_id,bearer_digest=self.digests[1])
        checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])

    def test_locked_shared_cost_change_cannot_be_reallocated(self):
        revision,_,_=self.start(shared_locked=True)
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['price_paise']+=10
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        self.assertFalse(result['alternatives'])

    def test_catalog_change_invalidates_discovered_review(self):
        revision,_,_=self.start()
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        review=result['alternatives'][0]['review_id']
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='replacement-shared')['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with self.assertRaises(groups.GroupConflict):mixed.approve(self.db,1,self.gid,review,bearer_digest=self.digests[1])

    def test_invalid_resource_guard_fails_closed(self):
        revision,_,_=self.start()
        with patch.dict('os.environ',{'TWIGGY_MIXED_REPAIR_COMBINATIONS':'0'}):
            with self.assertRaises(groups.GroupConflict):mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])

    def test_foreign_city_listings_do_not_exhaust_local_candidate_budget(self):
        revision,_,_=self.start()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            foreign=copy.deepcopy(catalog[0]);foreign['id']='foreign-venue';foreign['city']='Other town'
            template=foreign['dishes'][0];foreign['dishes']=[]
            for index in range(40):
                item=copy.deepcopy(template);item.update(id=f'a-foreign-{index:02d}',available=True)
                foreign['dishes'].append(item)
            catalog.append(foreign)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with patch.dict('os.environ',{'TWIGGY_MIXED_REPAIR_CANDIDATES':'12'}):
            result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED',result)
        self.assertLessEqual(result['candidate_checks'],12)

    def test_relabeling_dish_and_restaurant_ids_preserves_bounded_repair(self):
        revision,_,_=self.start()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            venue=catalog[0]
            target=next(d for d in venue['dishes'] if d['id']=='replacement-personal')
            target['id']='z-original-label';target['name']='Equivalent candidate'
            decoy=copy.deepcopy(target);decoy.update(id='a-other-label',name='Different priced candidate',price_paise=target['price_paise']+137)
            venue['dishes'].append(decoy)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        def find():
            with patch.dict('os.environ',{'TWIGGY_MIXED_REPAIR_CHOICES_PER_SELECTION':'1'}):
                result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
            self.assertEqual(result['status'],'PREPARED',result)
            self.assertFalse(result['search_complete'])
            view=mixed.inspect(self.db,1,self.gid,result['alternatives'][0]['review_id'],bearer_digest=self.digests[1])
            return view['after_personal'][0]['dish_id']
        self.assertEqual(find(),'z-original-label')
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            venue=catalog[0];venue['id']='unfamiliar-renamed-venue'
            next(d for d in venue['dishes'] if d['id']=='z-original-label')['id']='a-renamed-label'
            next(d for d in venue['dishes'] if d['id']=='a-other-label')['id']='z-renamed-other'
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        self.assertEqual(find(),'a-renamed-label')

    def test_large_local_catalog_uses_bounded_candidate_working_set(self):
        import heapq
        revision,_,_=self.start()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            venue=catalog[0];source=next(d for d in venue['dishes'] if d['id']=='replacement-personal')
            for index in range(2000):
                dish=copy.deepcopy(source)
                dish.update(id=f'unfamiliar-{index:04d}',name=f'Listing {index}',price_paise=source['price_paise']+500+index)
                venue['dishes'].append(dish)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        choose=heapq.nsmallest
        with patch.dict('os.environ',{'TWIGGY_MIXED_REPAIR_CANDIDATES':'8','TWIGGY_MIXED_REPAIR_CHOICES_PER_SELECTION':'1'}), \
             patch.object(mixed.heapq,'nsmallest',wraps=choose) as bounded:
            result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED',result)
        self.assertLessEqual(result['candidate_checks'],8)
        self.assertFalse(result['search_complete'])
        self.assertTrue(bounded.called)
        self.assertTrue(all(call.args[0]<=3 for call in bounded.call_args_list))

    def test_equivalent_unicode_cities_preserve_group_repair(self):
        revision,_,_=self.start()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:restaurant['city']='Café Harbor'
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,ensure_ascii=False),))
            db.execute('UPDATE users SET city=? WHERE id IN (1,2,3)',('Cafe\u0301 Harbor',))
        result=mixed.automatic_repair(self.db,1,self.gid,revision,bearer_digest=self.digests[1])
        self.assertEqual(result['status'],'PREPARED',result)
        self.assertTrue(result['alternatives'])

    def test_varying_participant_counts_and_weights_keep_exact_approval(self):
        with connect(self.db) as db:
            for uid in (4,5):
                db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',(uid,'veg','[]','Pune',500))
                token='synthetic-varied-member-'+str(uid)
                db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(token.encode()).hexdigest(),uid))
                self.digests[uid]=sha256(token.encode()).hexdigest()
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for original,replacement in (('d4','adapted-individual'),('d1','adapted-shared')):
                source=next(dish for venue in catalog for dish in venue['dishes'] if dish['id']==original)
                clone=copy.deepcopy(source);clone.update(id=replacement,name='Alternative '+replacement)
                catalog[0]['dishes'].append(clone)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        for size in (2,4,5):
            with self.subTest(participants=size):
                with connect(self.db) as db:
                    catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    for dish in catalog[0]['dishes']:
                        if dish['id'] in ('d1','d4'):dish['available']=True
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                uids=list(range(1,size+1));group=groups.create(self.db,1,100000,bearer_digest=self.digests[1]);gid=group['group_id'];revision=group['revision']
                for uid in uids[1:]:
                    invitation=groups.invite(self.db,1,gid,revision,bearer_digest=self.digests[1])
                    joined=groups.join(self.db,uid,invitation['token'],bearer_digest=self.digests[uid]);revision=joined['revision']
                state=groups.inspect(self.db,1,gid,bearer_digest=self.digests[1])
                revision=groups.select(self.db,1,gid,revision,state['selection_revision'],
                    [{'dish_id':'d4','quantity':1,'locked':False}],bearer_digest=self.digests[1])['revision']
                identities={uid:groups.inspect(self.db,uid,gid,bearer_digest=self.digests[uid])['member_id'] for uid in uids}
                shares=[{'member_id':identities[uid],'weight':uid} for uid in uids]
                review=mixed.basket.propose(self.db,1,gid,revision,
                    [{'selection_id':None,'dish_id':'d1','quantity':1,'shares':shares}],bearer_digest=self.digests[1])['review_id']
                for uid in uids:mixed.basket.approve(self.db,uid,gid,review,bearer_digest=self.digests[uid])
                revision=mixed.basket.apply(self.db,1,gid,review,bearer_digest=self.digests[1])['group_revision']
                with connect(self.db) as db:
                    catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    for dish in catalog[0]['dishes']:
                        if dish['id'] in ('d1','d4'):dish['available']=False
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                found=mixed.automatic_repair(self.db,1,gid,revision,bearer_digest=self.digests[1])
                self.assertEqual(found['status'],'PREPARED',found)
                rid=found['alternatives'][0]['review_id']
                views=[mixed.inspect(self.db,uid,gid,rid,bearer_digest=self.digests[uid]) for uid in uids]
                self.assertEqual(sum(view['my_after_paise'] for view in views),views[0]['total_paise'])
                own_shares=[view['after_shared'][0]['my_share'] for view in views]
                self.assertTrue(all(share is not None for share in own_shares))
                self.assertEqual({share['member_id']:share['weight'] for share in own_shares},
                                 {item['member_id']:item['weight'] for item in shares})
                for uid in uids[:-1]:mixed.approve(self.db,uid,gid,rid,bearer_digest=self.digests[uid])
                with self.assertRaises(groups.GroupConflict):mixed.apply(self.db,1,gid,rid,bearer_digest=self.digests[1])
                mixed.approve(self.db,uids[-1],gid,rid,bearer_digest=self.digests[uids[-1]])
                revision=mixed.apply(self.db,1,gid,rid,bearer_digest=self.digests[1])['group_revision']
                draft=checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,gid,revision)
                self.assertEqual(draft['snapshot']['total_paise'],views[0]['total_paise'])
                self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,gid,draft['checkout_id'],'order')['status'],'COMMITTED')


class AutomaticMixedRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_discovery_does_not_block_event_loop(self):
        from backend import genie
        started=threading.Event();release=threading.Event()
        def slow(*args,**kwargs):
            started.set();release.wait(timeout=2)
            return {'status':'NEEDS_CUSTOMER_DECISION'}
        with patch.object(genie,'guard'),patch.object(genie,'group_authorized_call',side_effect=slow):
            task=asyncio.create_task(genie.discover_mixed_basket_repair('fixture',genie.GroupRevision(expected_revision=1),None,'1','session'))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait,1))
                await asyncio.wait_for(asyncio.sleep(0),.25)
                self.assertFalse(task.done())
            finally:
                release.set()
                await task


if __name__=='__main__':unittest.main()
