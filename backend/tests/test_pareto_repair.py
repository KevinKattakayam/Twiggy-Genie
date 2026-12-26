"""Compare the bounded application search with a separate small enumerator."""
from collections import Counter
from copy import deepcopy
from itertools import product
import random
import unittest
from backend import allocation_verifier, planning
from evals.scoped_repair_comparison import fixture, independent_feasible


class ParetoRepairTest(unittest.TestCase):
    def setUp(self):
        self.catalog=fixture()
        self.user={'id':1,'diet':'veg','allergens':['peanut'],'city':'Testville','budget':1000,
                   'address':'','latitude':0,'longitude':0}
        self.conf={'version':0,'budget_paise':60000,'request_allergens':[],'request_diet':None,
                   'max_eta_minutes':None,'per_item_budget_paise':None,'spice_required':False,
                   'min_spice_level':None,'max_spice_level':None}
        self.slots=[{'id':'first','quantity':1,'locked':False,'dish_id':'a','requirements':{}},
                    {'id':'second','quantity':1,'locked':False,'dish_id':'b','requirements':{}}]
        self.pools=[['a','b','c','d'],['a','b','c','d']]

    def solve(self,**extra):
        return planning.plan_basket(self.user,self.conf,self.catalog,deepcopy(self.pools),
            original={'a':1,'b':1},quantities=[1,1],original_assignment=['a','b'],
            return_alternatives=True,return_pareto=True,
            slot_validator=lambda choice:allocation_verifier.verify(self.user,self.conf,self.catalog,self.slots,choice),**extra)

    def test_complete_frontier_matches_independent_enumeration(self):
        prices={d['id']:d['price_paise'] for r in self.catalog for d in r['dishes']}
        original={'a':1,'b':1}; eligible=[]
        for choice in product(*self.pools):
            if not independent_feasible(choice,self.slots,self.catalog,60000): continue
            basket=Counter(choice); retained=sum(min(q,basket.get(d,0)) for d,q in original.items())
            assignments=sum(x==y for x,y in zip(choice,['a','b']))
            cost=sum(prices[d]*q for d,q in basket.items())
            eligible.append((choice,(-retained,-assignments,2-assignments,cost)))
        def dominates(a,b): return all(x<=y for x,y in zip(a,b)) and any(x<y for x,y in zip(a,b))
        expected={choice for choice,vector in eligible if not any(dominates(other,vector) for _,other in eligible)}
        result=self.solve(max_frontier_options=1000); frontier=result['pareto']
        self.assertEqual(frontier['status'],'COMPLETE_PARETO_FRONTIER_WITHIN_DECLARED_SPACE')
        self.assertFalse(frontier['candidate_generation_complete'])
        self.assertEqual({tuple(x['slot_assignments']) for x in frontier['alternatives']},expected)

    def test_bounded_unknown_and_truncated_never_claim_complete_frontier(self):
        self.assertEqual(self.solve(max_combinations=2)['pareto']['status'],'NONDOMINATED_DISCOVERED')
        self.assertEqual(self.solve(max_frontier_options=1)['pareto']['status'],'NONDOMINATED_DISCOVERED')
        self.catalog[0]['dishes'][0]['allergens']=None
        result=self.solve()
        self.assertEqual(result['pareto']['status'],'NONDOMINATED_DISCOVERED')
        self.assertTrue(result['pareto']['unknown_feasibility_seen'])

    def test_contract_and_known_budget_pruning_against_exhaustive_frontier(self):
        self.conf['budget_paise']=35000
        result=self.solve(max_frontier_options=1000)
        contract=result['solver_contract']
        self.assertEqual(contract['solver_mode'],'EXACT_DECLARED_SPACE')
        self.assertEqual(contract['declared_search_space'],16)
        self.assertGreater(contract['pruned_combinations'],0)
        self.assertEqual(contract['explored_combinations'],16)
        self.assertTrue(contract['search_complete'])
        self.assertFalse(contract['candidate_generation_complete'])
        self.assertEqual(contract['pareto_completeness'],'COMPLETE_WITHIN_DECLARED_SPACE')
        prices={d['id']:d['price_paise'] for r in self.catalog for d in r['dishes']}
        feasible=[]
        for choice in product(*self.pools):
            if independent_feasible(choice,self.slots,self.catalog,35000):
                basket=Counter(choice); retained=sum(min(q,basket.get(d,0)) for d,q in {'a':1,'b':1}.items())
                same=sum(a==b for a,b in zip(choice,['a','b']))
                feasible.append((choice,(-retained,-same,2-same,sum(prices[d]*q for d,q in basket.items()))))
        def dominates(a,b): return all(x<=y for x,y in zip(a,b)) and any(x<y for x,y in zip(a,b))
        expected={choice for choice,vector in feasible if not any(dominates(other,vector) for _,other in feasible)}
        self.assertEqual({tuple(x['slot_assignments']) for x in result['pareto']['alternatives']},expected)

    def test_bounded_contract_never_claims_exact_frontier(self):
        result=self.solve(max_combinations=2)
        self.assertEqual(result['solver_contract']['solver_mode'],'BOUNDED_ENUMERATION')
        self.assertEqual(result['solver_contract']['termination_reason'],'SEARCH_BUDGET_REACHED')
        self.assertEqual(result['solver_contract']['pareto_completeness'],'INCOMPLETE')
        self.assertEqual(result['solver_contract']['optimality_scope'],'NOT_PROVEN')

    def test_hybrid_exact_frontier_matches_independent_enumerator(self):
        prices={d['id']:d['price_paise'] for r in self.catalog for d in r['dishes']}
        self.conf['budget_paise']=35000
        result=self.solve(hybrid=True,max_frontier_options=1000)
        eligible=[]
        for choice in product(*self.pools):
            if not independent_feasible(choice,self.slots,self.catalog,35000): continue
            basket=Counter(choice); retained=sum(min(q,basket.get(d,0)) for d,q in {'a':1,'b':1}.items())
            same=sum(x==y for x,y in zip(choice,['a','b']))
            eligible.append((choice,(-retained,-same,2-same,sum(prices[d]*q for d,q in basket.items()))))
        def dominates(a,b):return all(x<=y for x,y in zip(a,b)) and any(x<y for x,y in zip(a,b))
        expected={choice for choice,vector in eligible if not any(dominates(other,vector) for _,other in eligible)}
        self.assertEqual({tuple(x['slot_assignments']) for x in result['pareto']['alternatives']},expected)
        c=result['solver_contract'];self.assertEqual(c['solver_mode'],'EXACT_BRANCH_AND_BOUND')
        self.assertTrue(c['search_complete']);self.assertGreater(c['pruned_combinations'],0)
        self.assertEqual(c['explored_combinations']+c['pruned_combinations'],16)

    def test_scenario_repair_witness_against_separate_exhaustive_reference(self):
        from backend import proactive_repair
        result=proactive_repair.evaluate(self.user,self.conf,self.catalog,self.slots,
            {'first':'a','second':'b'},{'first':['a','b','c','d'],'second':['a','b','c','d']},
            [{'type':'DISH_UNAVAILABLE','dish_id':'a'}])
        scenario=result['scenarios'][0];self.assertEqual(scenario['status'],'VERIFIED_REPAIR')
        hypothetical=deepcopy(self.catalog)
        next(d for r in hypothetical for d in r['dishes'] if d['id']=='a')['available']=False
        candidates=list(product(*self.pools))
        reference={choice for choice in candidates if independent_feasible(choice,self.slots,hypothetical,60000)}
        witness=scenario['repair_assignment']
        self.assertIn((witness['first'],witness['second']),reference)
        self.assertFalse(result['actionable'])

    def test_hybrid_prunes_a_whole_infeasible_subtree(self):
        self.conf['budget_paise']=1
        result=self.solve(hybrid=True)
        self.assertEqual(result['status'],'INFEASIBLE')
        self.assertEqual(result['solver_contract']['pruned_combinations'],16)
        self.assertEqual(result['solver_contract']['explored_combinations'],0)
        self.assertEqual(result['solver_contract']['expanded_nodes'],1)
        self.assertTrue(all(not independent_feasible(c,self.slots,self.catalog,1) for c in product(*self.pools)))

    def test_hybrid_bounded_search_never_claims_complete(self):
        result=self.solve(hybrid=True,max_combinations=2)
        c=result['solver_contract'];self.assertEqual(c['solver_mode'],'BOUNDED_BEST_FIRST')
        self.assertFalse(c['search_complete']);self.assertEqual(c['optimality_scope'],'NOT_PROVEN')
        self.assertIn(result['pareto']['status'],('NONDOMINATED_DISCOVERED','NO_VERIFIED_SOLUTION_FOUND'))
        self.assertLessEqual(c['explored_combinations'],2)

    def test_unknown_price_does_not_create_false_infeasibility(self):
        self.conf['budget_paise']=20000
        self.catalog[0]['dishes'][0]['price_paise']=None
        result=self.solve(hybrid=True)
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertTrue(result['solver_contract']['unknown_facts_observed'])
        self.assertNotEqual(result['pareto']['status'],'PROVEN_INFEASIBLE_WITHIN_DECLARED_SPACE')

    def test_complete_infeasibility_is_only_within_supplied_space(self):
        self.conf['budget_paise']=1
        result=self.solve()
        self.assertEqual(result['pareto']['status'],'PROVEN_INFEASIBLE_WITHIN_DECLARED_SPACE')
        self.assertFalse(result['pareto']['candidate_generation_complete'])

    def test_fixed_seed_frontiers_against_independent_enumerator(self):
        rng=random.Random(1514)
        prices={d['id']:d['price_paise'] for r in self.catalog for d in r['dishes']}
        for case in range(48):
            quantities=[rng.randint(1,2),rng.randint(1,2)]
            self.slots[0]['quantity'],self.slots[1]['quantity']=quantities
            self.conf['budget_paise']=rng.randrange(15000,100001,5000)
            original={'a':1,'b':1}
            outcomes=[]
            for choice in product(*self.pools):
                if not independent_feasible(choice,self.slots,self.catalog,self.conf['budget_paise']): continue
                basket=Counter()
                for dish,qty in zip(choice,quantities): basket[dish]+=qty
                retained=sum(min(q,basket.get(d,0)) for d,q in original.items())
                same=sum(x==y for x,y in zip(choice,['a','b']))
                outcomes.append((choice,(-retained,-same,2-same,sum(prices[d]*q for d,q in basket.items()))))
            def dominates(a,b): return all(x<=y for x,y in zip(a,b)) and any(x<y for x,y in zip(a,b))
            expected={choice for choice,vector in outcomes if not any(dominates(other,vector) for _,other in outcomes)}
            result=planning.plan_basket(self.user,self.conf,self.catalog,deepcopy(self.pools),
                original=original,quantities=quantities,original_assignment=['a','b'],
                return_alternatives=True,return_pareto=True,hybrid=True,max_frontier_options=1000,
                slot_validator=lambda choice:allocation_verifier.verify(self.user,self.conf,self.catalog,self.slots,choice))
            with self.subTest(case=case,quantities=quantities,budget=self.conf['budget_paise']):
                self.assertTrue(result['search_complete'])
                self.assertEqual(result['status']=='FEASIBLE',bool(expected))
                self.assertEqual({tuple(x['slot_assignments']) for x in result['pareto']['alternatives']},expected)
