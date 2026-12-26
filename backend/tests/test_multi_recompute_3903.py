"""Differential tests; the full path shares the production domain verifier."""
import copy
import json
import unittest
from backend import catalog_revision, recommendation_assurance as assurance, recommendation_recomputation as recompute
from backend.dev_api import connect
from backend.tests import test_recommendation_assurance as recommendation_fixture


class MultiRecomputeDifferential(unittest.TestCase):
    def test_local_changes_and_conservative_fallbacks(self):
        cases={'unrelated':3,'candidate':2,'revert':2,'restaurant':0,'addition':0,
               'missing_evidence':0,'duplicate':0,'malformed_graph':0,'account':0,'generation':0,
               'retained':2,'compacted':0}
        for scenario,expected_reuse in cases.items():
            with self.subTest(scenario=scenario):
                fixture=recommendation_fixture.RecommendationAssuranceTest('test_verified_identity_and_unknown_or_incompatible_are_distinct');fixture.setUp()
                try:
                    with connect(fixture.db) as db: db.execute("UPDATE users SET diet='nonveg',allergens='[]' WHERE id=1")
                    results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
                    ref=assurance.issue(fixture.db,fixture.owner,results,now=10)
                    assurance.verify(fixture.db,fixture.owner,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=11)
                    baseline=fixture.owner['recommendation_recomputation_baseline']
                    recompute.recompute(fixture.db,fixture.owner,baseline,now=11)
                    with connect(fixture.db) as db:
                        original=db.execute('SELECT restaurants,source FROM development_catalog').fetchone()
                        menu=json.loads(original[0]); updated=copy.deepcopy(menu)
                        if scenario=='unrelated': next(d for r in updated for d in r['dishes'] if d['id']=='ck-104')['price_paise']+=1
                        if scenario in ('candidate','revert','missing_evidence','malformed_graph','retained','compacted'):
                            next(d for r in updated for d in r['dishes'] if d['id']=='ck-100')['price_paise']+=1
                        if scenario=='restaurant': updated[0]['open']=False
                        if scenario=='addition': updated[0]['dishes'].append({**updated[0]['dishes'][0],'id':'new-candidate'})
                        if scenario=='duplicate': updated[0]['dishes'].append(copy.deepcopy(updated[0]['dishes'][0]))
                        if scenario=='account':
                            db.execute("UPDATE users SET budget=1 WHERE id=1")
                        elif scenario=='generation':
                            db.execute('DELETE FROM development_catalog')
                            db.execute('INSERT INTO development_catalog VALUES(1,?,?)',original)
                        else:
                            db.execute('BEGIN IMMEDIATE');changed=catalog_revision.replace_catalog(db,updated)
                            if scenario=='missing_evidence':
                                db.execute('DELETE FROM catalog_change_detail WHERE generation=? AND revision=?',(changed['binding']['generation'],changed['binding']['revision']))
                            if scenario in ('retained','compacted'):
                                floor=changed['binding']['revision'] + (1 if scenario=='compacted' else 0)
                                catalog_revision.compact_change_details(db,floor)
                    if scenario=='revert':
                        with connect(fixture.db) as db:
                            db.execute('BEGIN IMMEDIATE');catalog_revision.replace_catalog(db,menu)
                    if scenario=='malformed_graph':baseline['graph']['edges'].pop()
                    actual=recompute.recompute(fixture.db,fixture.owner,baseline,now=11)
                    full=recompute.recompute(fixture.db,fixture.owner,baseline,now=11,force_full=True)
                    self.assertEqual(actual['decisions'],full['decisions'])
                    self.assertEqual(actual['status'],full['status'])
                    self.assertEqual(actual['operational_recomputation']['reused'],expected_reuse)
                    self.assertEqual(actual['authorization'],'NOT_GRANTED')
                finally: fixture.tearDown()
