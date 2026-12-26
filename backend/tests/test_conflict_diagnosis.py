import unittest
from copy import deepcopy
from itertools import product,combinations
from backend.conflict_diagnosis import diagnose_slot_budgets
from evals.scoped_repair_comparison import fixture,independent_feasible


class ConflictDiagnosisTest(unittest.TestCase):
    def setUp(self):
        self.user={'id':1,'diet':'veg','allergens':['peanut'],'city':'Testville','budget':1000,'address':'','latitude':0,'longitude':0}
        self.conf={'version':0,'budget_paise':80000,'request_allergens':[],'request_diet':None,'max_eta_minutes':None,'per_item_budget_paise':None,'spice_required':False,'min_spice_level':None,'max_spice_level':None}
        self.catalog=fixture()
        self.slots=[{'id':'first','quantity':1,'locked':False,'dish_id':None,'requirements':{'budget_paise':14000}},
                    {'id':'second','quantity':1,'locked':False,'dish_id':None,'requirements':{'budget_paise':20000}}]
        self.pools=[['a','b','c','d'],['a','b','c','d']]
    def diagnose(self,**kw):return diagnose_slot_budgets(self.user,self.conf,self.catalog,self.slots,self.pools,**kw)
    def test_subset_minimal_budget_with_independent_enumeration(self):
        result=self.diagnose();self.assertEqual(result['status'],'SUBSET_MINIMAL_CONFLICT')
        self.assertEqual(result['conflict'],['slot:first:budget_paise'])
        self.assertFalse(result['minimum_cardinality_proven']);self.assertFalse(result['actionable'])
        self.assertEqual(len(result['informational_counterfactuals']),1)
        self.assertFalse(result['informational_counterfactuals'][0]['actionable'])
        self.assertFalse(result['informational_counterfactuals'][0]['minimum_increase_proven'])
        choices=list(product(*self.pools))
        self.assertFalse(any(independent_feasible(c,self.slots,self.catalog,80000) for c in choices))
        relaxed=deepcopy(self.slots);relaxed[0]['requirements'].pop('budget_paise')
        self.assertTrue(any(independent_feasible(c,relaxed,self.catalog,80000) for c in choices))
        witness=result['informational_counterfactuals'][0]['assignment']
        self.assertTrue(independent_feasible([witness['first'],witness['second']],relaxed,self.catalog,80000))
        prices={d['id']:d['price_paise'] for r in self.catalog for d in r['dishes']}
        self.assertEqual(result['informational_counterfactuals'][0]['additional_for_witness_paise'],prices[witness['first']]-14000)
    def test_immutable_background_infeasible(self):
        self.conf['budget_paise']=None;self.user['budget']=1
        self.assertEqual(self.diagnose()['status'],'IMMUTABLE_BACKGROUND_INFEASIBLE')

    def test_shared_budget_conflict_with_monotone_profile_fallback(self):
        self.slots=self.slots[:1];self.slots[0]['requirements']={};self.pools=[['d']]
        self.conf['budget_paise']=15000
        result=self.diagnose()
        self.assertEqual(result['status'],'SUBSET_MINIMAL_CONFLICT')
        self.assertEqual(result['conflict'],['order:budget_paise'])
        witness=result['informational_counterfactuals'][0]
        self.assertEqual((witness['current_shared_budget_paise'],witness['sufficient_for_witness_paise']), (15000,21000))
        self.assertFalse(witness['actionable']);self.assertFalse(witness['minimum_increase_proven'])
        self.assertFalse(independent_feasible(['d'],self.slots,self.catalog,15000))
        self.assertTrue(independent_feasible(['d'],self.slots,self.catalog,100000))

    def test_shared_override_with_stricter_profile_fallback_stays_background(self):
        self.slots=self.slots[:1];self.slots[0]['requirements']={};self.pools=[['d']]
        self.user['budget']=100;self.conf['budget_paise']=15000
        result=self.diagnose()
        self.assertEqual(result['shared_budget_diagnosis'],'IMMUTABLE_OR_UNSUPPORTED')
        self.assertEqual(result['status'],'UNSUPPORTED_BACKGROUND_INFEASIBILITY')
    def test_unknown_and_duplicate_are_not_proven_infeasible(self):
        self.catalog[0]['dishes'][0]['allergens']=None
        self.pools=[['a'],['a']]
        self.slots[0]['requirements']['budget_paise']=100000
        self.slots[1]['requirements']['budget_paise']=100000
        self.assertEqual(self.diagnose()['status'],'UNKNOWN_AUTHORITATIVE_INFORMATION')
        self.catalog[0]['dishes'].append(deepcopy(self.catalog[0]['dishes'][0]))
        self.assertEqual(self.diagnose()['status'],'UNKNOWN_AUTHORITATIVE_INFORMATION')
    def test_limits_never_claim_minimality(self):
        self.assertEqual(self.diagnose(max_assignments=2)['status'],'INCOMPLETE_SEARCH')
        self.assertEqual(self.diagnose(max_calls=1)['status'],'DIAGNOSTIC_BUDGET_EXHAUSTED')

    def test_interacting_diet_and_budget_has_independent_minimality_witnesses(self):
        self.slots=self.slots[:1];self.pools=[['c','d']]
        self.slots[0]['requirements']={'budget_paise':20000,'diet':'jain'}
        result=self.diagnose()
        self.assertEqual(result['status'],'SUBSET_MINIMAL_CONFLICT')
        self.assertEqual(set(result['conflict']),{'slot:first:budget_paise','slot:first:diet'})
        for field in ('budget_paise','diet'):
            subset=deepcopy(self.slots);subset[0]['requirements'].pop(field)
            self.assertTrue(any(independent_feasible([choice],subset,self.catalog,80000) for choice in self.pools[0]))
        self.assertFalse(any(independent_feasible([choice],self.slots,self.catalog,80000) for choice in self.pools[0]))
        self.assertEqual([x['hypothetical_removed_constraint'] for x in result['informational_counterfactuals']],['slot:first:budget_paise'])
        self.assertTrue(next(x for x in result['constraint_details'] if x['kind']=='diet')['protected'])
        self.assertFalse(result['actionable'])

    def test_diet_only_conflict_produces_no_relaxation_suggestion(self):
        self.slots=self.slots[:1];self.pools=[['c']]
        self.slots[0]['requirements']={'diet':'jain'}
        result=self.diagnose()
        self.assertEqual(result['conflict'],['slot:first:diet'])
        self.assertEqual(result['informational_counterfactuals'],[])

    def test_independent_subset_reference_finds_two_distinct_conflicts(self):
        self.slots[0]['requirements']={'budget_paise':14000}
        self.slots[1]['requirements']={'budget_paise':14000}
        pools=[['c','d'],['c','d']];self.pools=pools
        all_ids={'slot:first:budget_paise','slot:second:budget_paise'}
        def feasible(active):
            trial=deepcopy(self.slots)
            for slot in trial:
                if f"slot:{slot['id']}:budget_paise" not in active:slot['requirements'].pop('budget_paise')
            return any(independent_feasible(choice,trial,self.catalog,80000) for choice in product(*pools))
        subsets=[set(),{next(iter(all_ids))},all_ids-{next(iter(all_ids))},all_ids]
        minimal=[s for s in subsets if not feasible(s) and all(feasible(s-{x}) for x in s)]
        self.assertEqual({frozenset(x) for x in minimal},{frozenset([x]) for x in all_ids})
        result=self.diagnose()
        self.assertEqual(result['status'],'SUBSET_MINIMAL_CONFLICT')
        self.assertIn(frozenset(result['conflict']),{frozenset(x) for x in minimal})
        self.assertTrue(result['conflict_enumeration_complete'])
        self.assertEqual({frozenset(x) for x in result['minimal_conflicts']},{frozenset(x) for x in minimal})
        self.assertEqual(result['smallest_conflict_size_found'],1)
        self.assertGreater(result['cache_hits'],0)
        self.assertFalse(result['minimum_cardinality_proven'])

    def test_multiple_conflict_enumeration_respects_oracle_budget(self):
        self.slots[1]['requirements']={'budget_paise':14000}
        result=self.diagnose(max_calls=4)
        self.assertFalse(result.get('conflict_enumeration_complete',False))
        self.assertFalse(result.get('minimum_cardinality_proven',False))
        self.assertLessEqual(result['oracle_calls'],4)

    def test_shared_and_scoped_interaction_independent_reference(self):
        self.slots[0]['requirements']={'budget_paise':14000}
        self.slots[1]['requirements']={}
        self.pools=[['c','e'],['c','f']]; self.conf['budget_paise']=33000
        result=self.diagnose()
        self.assertEqual(result['status'],'SUBSET_MINIMAL_CONFLICT')
        self.assertEqual(set(result['conflict']),{'slot:first:budget_paise','order:budget_paise'})
        choices=list(product(*self.pools))
        self.assertFalse(any(independent_feasible(c,self.slots,self.catalog,33000) for c in choices))
        relaxed=deepcopy(self.slots);relaxed[0]['requirements'].pop('budget_paise')
        self.assertTrue(any(independent_feasible(c,relaxed,self.catalog,33000) for c in choices))
        self.assertTrue(any(independent_feasible(c,self.slots,self.catalog,100000) for c in choices))
        self.assertEqual({w['hypothetical_removed_constraint'] for w in result['informational_counterfactuals']},
                         {'slot:first:budget_paise','order:budget_paise'})
        self.assertTrue(all(not w['actionable'] for w in result['informational_counterfactuals']))

    def test_independent_minimum_cardinality_reference_small_cases(self):
        scenarios=[({'budget_paise':14000},['c','d']),
                   ({'budget_paise':20000,'diet':'jain'},['c','d']),
                   ({'diet':'jain'},['c'])]
        for requirements,pool in scenarios:
            slots=[{'id':'first','quantity':1,'locked':False,'dish_id':None,'requirements':requirements}]
            fields=list(requirements); subsets=[]
            for n in range(len(fields)+1):
                for selected in combinations(fields,n):
                    trial=deepcopy(slots);trial[0]['requirements']={k:requirements[k] for k in selected}
                    feasible=any(independent_feasible([choice],trial,self.catalog,80000) for choice in pool)
                    subsets.append((frozenset(selected),feasible))
            minimal=[s for s,feasible in subsets if not feasible and all(
                any(t==s-{x} and ok for t,ok in subsets) for x in s)]
            reference={frozenset('slot:first:'+field for field in s) for s in minimal}
            result=diagnose_slot_budgets(self.user,self.conf,self.catalog,slots,[pool])
            self.assertTrue(result['conflict_enumeration_complete'])
            self.assertEqual({frozenset(x) for x in result['minimal_conflicts']},reference)
            self.assertEqual(result['smallest_conflict_size_found'],min(map(len,minimal)))
            self.assertFalse(result['minimum_cardinality_proven'])

if __name__=='__main__':unittest.main()
