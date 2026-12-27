"""Bounded city graph differential; full path shares production domain logic."""
import copy
import json
import unittest
import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from backend import catalog_revision, recommendation_recomputation as subject
from backend.dev_api import connect
from backend.tests import test_recommendation_assurance as fixture_module


def concurrent_city_update(path,started,done):
    with connect(path) as db:
        started.set();db.execute('BEGIN IMMEDIATE')
        menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
        next(d for r in menu for d in r['dishes'] if d['id']=='ck-103')['price_paise']+=1
        catalog_revision.replace_catalog(db,menu)
    done.set()


class CityRecomputationTest(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture_module.RecommendationAssuranceTest('test_verified_identity_and_unknown_or_incompatible_are_distinct');self.fixture.setUp()
        self.db=self.fixture.db;self.session=self.fixture.owner
        with connect(self.db) as db:db.execute("UPDATE users SET diet='nonveg',allergens='[]' WHERE id=1")
        self.request={'quantity':1,'budget_paise':None,'diet':None,'allergens':[],'min_spice_level':None,'max_spice_level':None}
    def tearDown(self):self.fixture.tearDown()
    def run_subject(self,full=False):return subject.city_recommendations(self.db,self.session,self.request,force_full=full)
    def edit(self,fn):
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE');menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]);fn(menu)
            result=catalog_revision.replace_catalog(db,menu)
            self.assertEqual(result['completeness'],'complete')
    def assert_reference(self,actual):
        full=self.run_subject(True)
        self.assertEqual((actual['candidates'],actual['ranking']),(full['candidates'],full['ranking']))
        self.assertEqual(actual['authorization'],'NOT_GRANTED')
    def test_relevant_price_propagates_and_reuses_unaffected(self):
        before=self.run_subject();total=before['execution']['discovered'];self.assertGreater(total,2)
        def change(menu):next(d for r in menu for d in r['dishes'] if d['id']=='ck-103')['price_paise']+=100
        self.edit(change);actual=self.run_subject();self.assert_reference(actual)
        self.assertEqual((actual['execution']['recomputed'],actual['execution']['reused']),(1,total-1))
        self.assertGreater(actual['execution']['transitively_affected_nodes'],1)

    def test_unicode_equivalent_customer_city_uses_same_candidate_pool(self):
        def rename(menu):
            for restaurant in menu:
                if restaurant['city']=='Mysuru':
                    restaurant['city']='Sāgar Bay'
        self.edit(rename)
        with connect(self.db) as db:
            db.execute('UPDATE users SET city=? WHERE id=1',('Sāgar Bay',))
        expected=self.run_subject()
        with connect(self.db) as db:
            db.execute('UPDATE users SET city=? WHERE id=1',('Sa\u0304gar Bay',))
        equivalent=self.run_subject()
        self.assertGreater(expected['execution']['discovered'],0)
        self.assertEqual(equivalent['ranking'],expected['ranking'])
        self.assertEqual(equivalent['execution']['discovered'],expected['execution']['discovered'])
    def test_add_remove_and_reopen_rebuild_ranking(self):
        initial=self.run_subject();original=initial['execution']['discovered']
        def add(menu):
            clone=copy.deepcopy(next(d for r in menu for d in r['dishes'] if d['id']=='ck-103'))
            clone.update(id='new-dish',price_paise=1000);menu[0]['dishes'].append(clone)
        self.edit(add);added=self.run_subject();self.assert_reference(added)
        self.assertEqual(added['ranking'][0],'new-dish');self.assertEqual(added['execution']['discovered'],original+1)
        self.assertEqual(added['execution']['reused'],original)
        def remove(menu):menu[0]['dishes']=[x for x in menu[0]['dishes'] if x['id']!='new-dish']
        self.edit(remove);removed=self.run_subject();self.assert_reference(removed);self.assertNotIn('new-dish',removed['ranking'])
        def reopen(menu):next(r for r in menu if r['id']=='v-23')['open']=True
        self.edit(reopen);opened=self.run_subject();self.assert_reference(opened);self.assertIn('cl-300',opened['ranking'])

    def test_large_city_falls_back_to_complete_recomputation(self):
        before=self.run_subject()
        self.assertIn('city_recommendation_cache',self.session)
        def expand(menu):
            original=next(d for r in menu for d in r['dishes'] if d['id']=='ck-103')
            for n in range(24):
                dish=copy.deepcopy(original)
                dish.update(id='large-city-%02d'%n,price_paise=1000+n)
                menu[0]['dishes'].append(dish)
        self.edit(expand)
        result=self.run_subject();self.assert_reference(result)
        self.assertEqual(result['scope'],'complete_city_listings_full_recompute')
        self.assertEqual(result['execution']['discovered'],before['execution']['discovered']+24)
        self.assertEqual(result['execution']['recomputed'],result['execution']['discovered'])
        self.assertEqual(result['execution']['reused'],0)
        self.assertEqual(result['execution']['fallback'],'city_pool_exceeds_selective_scope')
        self.assertEqual(result['ranking'][0],'large-city-00')
        self.assertNotIn('city_recommendation_cache',self.session)
        from backend import commerce
        with patch.dict('os.environ',{'TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES':'20'}):
            with self.assertRaises(commerce.Rejected):self.run_subject()
        with patch.dict('os.environ',{'TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES':'invalid'}):
            with self.assertRaises(commerce.Rejected):self.run_subject()
    def test_requirement_change_and_incomplete_evidence_fall_back(self):
        self.run_subject();self.request['quantity']=2;self.request['budget_paise']=25000
        changed=self.run_subject();self.assert_reference(changed)
        self.assertEqual(changed['execution']['reused'],0)
        with connect(self.db) as db:
            raw=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
            db.execute('UPDATE development_catalog SET restaurants=?',(raw+' ',))
        fallback=self.run_subject();self.assert_reference(fallback)
        self.assertEqual(fallback['execution']['reused'],0)
        self.assertEqual(fallback['execution']['fallback'],'incomplete_or_invalid_dependency_evidence')

    def test_conversational_guard_checks_meal_state_in_authoritative_snapshot(self):
        from backend import commerce,meal_intent
        meal_intent.edit(self.db,1,{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':2})
        with self.assertRaises(commerce.Rejected):
            subject.city_recommendations(self.db,self.session,self.request,require_empty_meal=True)
    def test_typed_shared_constraints_invalidate_all_candidates(self):
        self.run_subject()
        for update in ({'quantity':2},{'diet':'jain'},{'allergens':['peanut']},{'min_spice_level':3}):
            self.request={**self.request,**update}
            actual=self.run_subject();self.assert_reference(actual)
            self.assertEqual(actual['execution']['reused'],0)
            self.assertEqual(actual['execution']['recomputed'],actual['execution']['discovered'])

    def test_history_retention_boundary_forces_full_recompute(self):
        start=self.run_subject()
        def change(menu):next(d for r in menu for d in r['dishes'] if d['id']=='ck-103')['price_paise']+=1
        self.edit(change);self.edit(change)
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE');catalog_revision.compact_revision_history(db,2)
        result=self.run_subject();self.assert_reference(result)
        self.assertEqual(result['execution']['reused'],0)
        self.assertEqual(result['execution']['fallback'],'incomplete_or_invalid_dependency_evidence')
        self.assertEqual(result['execution']['discovered'],start['execution']['discovered'])

    def test_concurrent_authoritative_update_returns_consistent_snapshot(self):
        from backend import allocation_verifier
        prior=self.run_subject();before=prior['catalog_revision']
        # Force fresh verification and pause it while a separate process starts
        # a real SQLite write; only the acceptance gate is substituted.
        self.session.pop('city_recommendation_cache',None)
        ctx=multiprocessing.get_context('spawn')
        entered=threading.Event();release=threading.Event();started=ctx.Event();done=ctx.Event()
        original=allocation_verifier.verify
        def gated(*args,**kwargs):
            if not entered.is_set():entered.set();release.wait(10)
            return original(*args,**kwargs)
        with patch.object(allocation_verifier,'verify',side_effect=gated), ThreadPoolExecutor(max_workers=1) as pool:
            running=pool.submit(self.run_subject)
            self.assertTrue(entered.wait(5))
            writer=ctx.Process(target=concurrent_city_update,args=(self.db,started,done));writer.start()
            try:
                self.assertTrue(started.wait(5));self.assertFalse(done.wait(.2));release.set()
                snapshot=running.result(timeout=15);writer.join(15);self.assertEqual(writer.exitcode,0)
            finally:
                release.set();writer.join(15)
                if writer.is_alive():writer.terminate();writer.join()
        self.assertEqual(snapshot['catalog_revision'],before)
        after=self.run_subject();self.assertEqual(after['catalog_revision']['revision'],before['revision']+1)
        self.assert_reference(after)
        self.assertEqual(snapshot['authorization'],'NOT_GRANTED')

    def test_newly_eligible_and_restaurant_closure(self):
        prior=self.run_subject();self.assertNotIn('ck-102',prior['ranking'])
        def enable(menu):
            dish=next(d for r in menu for d in r['dishes'] if d['id']=='ck-102')
            dish.update(available=True,price_paise=10000)
        self.edit(enable);now=self.run_subject();self.assert_reference(now)
        self.assertEqual(now['ranking'][0],'ck-102')
        def close(menu):next(r for r in menu if r['id']=='v-21')['open']=False
        self.edit(close);closed=self.run_subject();self.assert_reference(closed)
        self.assertEqual(closed['ranking'],[])
        self.assertGreater(closed['execution']['recomputed'],1)

    def test_change_and_revert_still_invalidates_affected_candidate(self):
        first=self.run_subject()
        def plus(menu):next(d for r in menu for d in r['dishes'] if d['id']=='ck-103')['price_paise']+=1
        def minus(menu):next(d for r in menu for d in r['dishes'] if d['id']=='ck-103')['price_paise']-=1
        self.edit(plus);self.edit(minus)
        result=self.run_subject();self.assert_reference(result)
        self.assertEqual(result['execution']['recomputed'],1)
        self.assertEqual(result['execution']['reused'],first['execution']['discovered']-1)
        self.assertEqual(result['catalog_revision']['revision'],first['catalog_revision']['revision']+2)

    def test_generation_replacement_restart_and_duplicate_fail_closed(self):
        first=self.run_subject()
        with connect(self.db) as db:
            row=db.execute('SELECT restaurants,source FROM development_catalog').fetchone()
            db.execute('DELETE FROM development_catalog');db.execute('INSERT INTO development_catalog VALUES(1,?,?)',row)
        changed=self.run_subject();self.assert_reference(changed)
        self.assertNotEqual(changed['catalog_revision']['generation'],first['catalog_revision']['generation'])
        self.assertEqual(changed['execution']['reused'],0)
        restart=subject.city_recommendations(self.db,{'uid':1},self.request)
        self.assertEqual(restart['execution']['reused'],0)
        def duplicate(menu):menu[0]['dishes'].append(copy.deepcopy(menu[0]['dishes'][0]))
        with connect(self.db) as db:
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]);duplicate(menu)
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(menu),))
        from backend import commerce
        with self.assertRaises(commerce.Rejected):self.run_subject()

    def test_malformed_graph_falls_back(self):
        self.run_subject();self.session['city_recommendation_cache']['graph']['edges'].pop()
        actual=self.run_subject();self.assert_reference(actual)
        self.assertEqual(actual['execution']['reused'],0)
