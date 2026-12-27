"""Automatic mixed repair creates reviewed, independently verified alternatives."""
import asyncio
import json
import copy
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
