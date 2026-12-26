"""Synthetic, read-only planning cases with independently known answers."""
import copy
import unittest

from backend.planning import order_repair_candidates, plan_basket, single_limit_alternatives


class PlanningTest(unittest.TestCase):
    def setUp(self):
        self.user = {'diet':'veg', 'allergens':['peanut'], 'city':'Pune', 'budget':500,
                     'address':'', 'latitude':0, 'longitude':0}
        self.conf = {'version':0, 'request_allergens':[], 'budget_paise':30000, 'max_eta_minutes':30}
        def dish(dish_id, price, prep, allergens):
            return {'id':dish_id, 'name':dish_id, 'kind':'veg', 'jain_friendly':True,
                    'allergens':allergens, 'available':True, 'price_paise':price, 'prep_minutes':prep}
        self.catalog = [{'id':'r', 'name':'Sample', 'city':'Pune', 'open':True,
                         'latitude':0, 'longitude':0, 'dishes':[
                             dish('a', 10000, 10, []), dish('b', 20000, 20, []),
                             dish('unsafe', 100, 5, ['peanut']), dish('late', 12000, 40, []),
                             dish('unknown', 100, 5, None),
                         ]}]

    def test_basket_excludes_unsafe_and_proves_cheapest(self):
        result = plan_basket(self.user, self.conf, self.catalog, [['a','unsafe'], ['b']])
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual([(i['dish_id'], i['quantity']) for i in result['snapshot']['items']], [('a',1),('b',1)])
        self.assertEqual(result['snapshot']['total_paise'], 30000)
        self.assertTrue(result['search_complete'])

    def test_infeasible_basket_reports_budget_conflict_without_relaxing_it(self):
        result = plan_basket(self.user, self.conf, self.catalog, [['b'],['b']])
        self.assertEqual(result['status'], 'INFEASIBLE')
        self.assertEqual(result['conflicts'], {'budget':1})
        self.assertEqual(result['candidate_combinations'], 1)
        self.assertFalse(result['missing_evidence'])

    def test_incomplete_search_discloses_candidate_coverage(self):
        result = plan_basket(self.user, self.conf, self.catalog, [['unsafe','b'],['b']], max_combinations=1)
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(result['checked'],1)
        self.assertEqual(result['candidate_combinations'],2)
        self.assertFalse(result['search_complete'])

    def test_infeasible_and_truncated_or_unknown(self):
        self.assertEqual(plan_basket(self.user, self.conf, self.catalog, [['b'],['b']])['status'], 'INFEASIBLE')
        self.assertEqual(plan_basket(self.user, self.conf, self.catalog, [['unsafe'],['a','b']], max_combinations=1)['status'], 'UNKNOWN')
        self.assertEqual(plan_basket(self.user, self.conf, self.catalog, [['unknown']])['status'], 'UNKNOWN')

    def test_missing_prices_and_unverified_spice_are_unknown(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['dishes'] = catalog[0]['dishes'][:2]
        catalog[0]['dishes'][0]['price_paise'] = None
        self.assertEqual(plan_basket(self.user, self.conf, catalog, [['a']])['status'], 'UNKNOWN')
        self.assertEqual(single_limit_alternatives(self.user, self.conf, catalog, {}, food_query='a')['status'], 'UNKNOWN')
        self.assertEqual(single_limit_alternatives(self.user, self.conf, catalog, {'a':1}, food_query='b')['status'], 'UNKNOWN')
        spicy = {**self.conf, 'spice_required':True}
        self.assertEqual(plan_basket(self.user, spicy, self.catalog, [['b']])['status'], 'UNKNOWN')
        self.assertEqual(single_limit_alternatives(self.user, spicy, self.catalog, {}, query='b')['status'], 'UNKNOWN')

    def test_numeric_spice_unknown_is_not_reported_as_complete_infeasibility(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['dishes'][0]['spice_level'] = None
        constraints = {**self.conf, 'min_spice_level':4, 'max_spice_level':5}
        no_known_candidate = plan_basket(self.user, constraints, catalog, [['a']])
        self.assertEqual((no_known_candidate['status'], no_known_candidate['search_complete']), ('UNKNOWN', True))
        alternatives = single_limit_alternatives(self.user, constraints, catalog, {}, query='a')
        self.assertEqual((alternatives['status'], alternatives['search_complete']), ('UNKNOWN', True))

        # A known but too-mild dish is a checked conflict, not missing evidence.
        catalog[0]['dishes'][0]['spice_level'] = 2
        known_conflict = plan_basket(self.user, constraints, catalog, [['a']])
        self.assertEqual((known_conflict['status'], known_conflict['search_complete']), ('INFEASIBLE', True))
        # A feasible item can be shown, but unknown candidates prevent a
        # minimum-change claim over this supplied candidate space.
        catalog[0]['dishes'][0]['spice_level'] = None
        catalog[0]['dishes'][1]['spice_level'] = 4
        mixed = plan_basket(self.user, constraints, catalog, [['a','b']], original={'a':1})
        self.assertEqual(mixed['status'], 'FEASIBLE')
        self.assertFalse(mixed['minimum_change_proven'])

    def test_repair_prefers_recorded_closer_spice_only_after_safety(self):
        catalog = copy.deepcopy(self.catalog)
        original = catalog[0]['dishes'][0]
        original.update(name='Rice bowl', available=False, spice_level=4)
        closer = catalog[0]['dishes'][1]
        closer.update(name='Rice meal', spice_level=3, price_paise=12000)
        unsafe = catalog[0]['dishes'][2]
        unsafe.update(name='Rice curry', spice_level=4)
        other = catalog[0]['dishes'][3]
        other.update(name='Rice dish', spice_level=1, prep_minutes=10, price_paise=12000)
        result = plan_basket(self.user, self.conf, catalog, [['late','unsafe','b']], original={'a':1})
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual(result['snapshot']['items'][0]['dish_id'], 'b')
        self.assertEqual((result['repair_evidence'][0]['original_spice_level'], result['repair_evidence'][0]['replacement_spice_level']), (4,3))

    def test_minimal_repair_preserves_other_item(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['dishes'][1]['available'] = False
        result = plan_basket(self.user, self.conf, catalog, [['a'], ['a','b','late']], original={'a':1,'b':1})
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual([(i['dish_id'], i['quantity']) for i in result['snapshot']['items']], [('a',2)])
        self.assertTrue(result['minimum_change_proven'])
        self.assertEqual(plan_basket(self.user, self.conf, catalog, [['a'],['b']], original={'a':1,'b':1})['status'], 'INFEASIBLE')

    def test_repair_prefers_literal_name_evidence_over_cheaper_unrelated_dish(self):
        catalog = copy.deepcopy(self.catalog)
        base = catalog[0]['dishes'][0]
        catalog[0]['cuisine'] = 'Indian'
        catalog[0]['dishes'] = [
            {**base, 'id':'old', 'name':'Paneer rice bowl', 'price_paise':22000, 'available':False},
            {**base, 'id':'rice', 'name':'Dal rice', 'price_paise':20000},
            {**base, 'id':'curry', 'name':'Vegetable curry', 'price_paise':10000},
            {**base, 'id':'unsafe', 'name':'Peanut rice', 'price_paise':100, 'allergens':['peanut']},
            {**base, 'id':'unknown', 'name':'Unknown rice', 'price_paise':100, 'allergens':None},
        ]
        result = plan_basket(self.user, self.conf, catalog, [['curry','old','rice','unsafe','unknown']], original={'old':1})
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual([(x['dish_id'],x['quantity']) for x in result['snapshot']['items']], [('rice',1)])
        self.assertEqual(result['repair_evidence'], [{'original_dish_id':'old', 'replacement_dish_id':'rice',
            'quantity_added':1, 'shared_words':['rice'], 'same_restaurant':True,
            'same_cuisine':True, 'unit_price_change_paise':-2000}])
        # An unknown-allergen candidate makes the search conservative even
        # though a known-safe feasible choice was found.
        self.assertFalse(result['minimum_change_proven'])

    def test_repair_does_not_invent_name_evidence(self):
        catalog = copy.deepcopy(self.catalog)
        old, replacement = catalog[0]['dishes'][:2]
        old.update(name='Paneer rice', available=False)
        replacement['name'] = 'Lentil curry'
        result = plan_basket(self.user, self.conf, catalog, [['b']], original={'a':1})
        self.assertEqual(result['repair_evidence'][0]['shared_words'], [])
        self.assertTrue(result['repair_evidence'][0]['same_restaurant'])

    def test_candidate_limit_prefers_recorded_name_overlap_before_id(self):
        catalog = copy.deepcopy(self.catalog)
        base = catalog[0]['dishes'][0]
        catalog[0]['dishes'] = [{**base, 'id':'old', 'name':'Paneer rice', 'available':False}] + [
            {**base, 'id':f'c{i:02}', 'name':'Vegetable curry'} for i in range(20)] + [
            {**base, 'id':'z', 'name':'Dal rice'}]
        choices = [{'id':dish['id']} for dish in catalog[0]['dishes'] if dish['available']]
        ordered = order_repair_candidates(choices, {'old':1}, catalog)
        self.assertEqual(ordered[0]['id'], 'z')
        self.assertIn('z', [choice['id'] for choice in ordered[:19]])

    def test_missing_original_price_is_not_a_fabricated_difference(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['dishes'][0].update(name='Paneer rice', available=False, price_paise=None)
        catalog[0]['dishes'][1].update(name='Dal rice', price_paise=20000)
        result = plan_basket(self.user, self.conf, catalog, [['a','b']], original={'a':1})
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual(result['repair_evidence'][0]['shared_words'], ['rice'])
        self.assertIsNone(result['repair_evidence'][0]['unit_price_change_paise'])

    def test_mixed_quantities_do_not_combine_restaurants(self):
        catalog = copy.deepcopy(self.catalog)
        base = catalog[0]['dishes'][0]
        catalog[0]['dishes'] = [dict(base, id='old', name='Paneer rice', available=False),
                               dict(base, id='keep', name='Roti'),
                               dict(base, id='local', name='Lentil curry')]
        other = {**catalog[0], 'id':'other', 'name':'Other restaurant',
                 'dishes':[dict(base, id='remote', name='Dal rice')]}
        result = plan_basket(self.user, self.conf, catalog+[other], [['keep'], ['local','remote'], ['local','remote']],
                             original={'keep':1,'old':2})
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual({i['dish_id']:i['quantity'] for i in result['snapshot']['items']}, {'keep':1,'local':2})
        self.assertTrue(result['search_complete'])
        self.assertEqual(result['repair_evidence'][0]['quantity_added'], 2)
        self.assertEqual(result['repair_evidence'][0]['shared_words'], [])

    def test_alternatives_budget_eta_unknown_and_exact(self):
        only = copy.deepcopy(self.catalog)
        only[0]['dishes'] = [only[0]['dishes'][1]]
        conf = {**self.conf, 'budget_paise':15000}
        result = single_limit_alternatives(self.user, conf, only, {})
        self.assertEqual((result['status'], result['alternatives'][0]['current'], result['alternatives'][0]['proposed']),
                         ('ALTERNATIVES', 15000, 20000))
        only[0]['dishes'][0]['prep_minutes'] = 40
        conf = {**self.conf, 'max_eta_minutes':30}
        result = single_limit_alternatives(self.user, conf, only, {})
        self.assertEqual((result['alternatives'][0]['limit'], result['alternatives'][0]['proposed']), ('max_eta_minutes', 40))
        only[0]['dishes'][0]['prep_minutes'] = None
        self.assertEqual(single_limit_alternatives(self.user, conf, only, {})['status'], 'UNKNOWN')
        only[0]['dishes'][0]['prep_minutes'] = 20
        self.assertEqual(single_limit_alternatives(self.user, conf, only, {})['status'], 'EXACT_MATCH')

    def test_multiple_limits_do_not_propose_single_relaxation(self):
        only = copy.deepcopy(self.catalog)
        only[0]['dishes'] = [only[0]['dishes'][1]]
        only[0]['dishes'][0]['prep_minutes'] = 40
        result = single_limit_alternatives(self.user, {**self.conf, 'budget_paise':15000}, only, {})
        self.assertEqual(result['alternatives'], [])
        self.assertEqual(result['status'], 'NO_ALTERNATIVE')

    def test_no_mutation_and_deterministic_ties(self):
        only = copy.deepcopy(self.catalog)
        only[0]['dishes'] = [only[0]['dishes'][0], {**only[0]['dishes'][0], 'id':'c'}]
        before = copy.deepcopy((self.user, self.conf, only))
        result = single_limit_alternatives(self.user, {**self.conf, 'budget_paise':9000}, only, {})
        self.assertEqual([item['dish_id'] for item in result['alternatives']], ['a','c'])
        self.assertEqual((self.user,self.conf,only), before)

    def test_alternatives_preserve_literal_query_and_cuisine(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['cuisine'] = 'Indian'
        catalog[0]['name'] = 'Kitchen'
        catalog[0]['rating'] = 4.5
        conf = {**self.conf, 'budget_paise':9000}
        result = single_limit_alternatives(self.user, conf, catalog, {}, query='b', cuisine='Indian', min_rating=4)
        self.assertEqual([item['dish_id'] for item in result['alternatives']], ['b'])
        self.assertNotIn('unsafe', [item['dish_id'] for item in result['alternatives']])
        self.assertEqual(single_limit_alternatives(self.user, conf, catalog, {}, query='missing')['status'], 'NO_ALTERNATIVE')
        self.assertEqual(single_limit_alternatives(self.user, conf, catalog, {}, cuisine='Italian')['status'], 'NO_ALTERNATIVE')

    def test_rating_filter_preserves_unknown_instead_of_assuming_infeasibility(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['rating'] = None
        result = single_limit_alternatives(self.user, self.conf, catalog, {}, min_rating=4)
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertTrue(result['insufficient_data_observed'])
        self.assertEqual(result['alternatives'], [])
        catalog[0]['rating'] = 3.5
        result = single_limit_alternatives(self.user, self.conf, catalog, {}, min_rating=4)
        self.assertEqual(result['status'], 'NO_ALTERNATIVE')
        self.assertFalse(result['insufficient_data_observed'])
        for invalid in (-1, 6, True, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                single_limit_alternatives(self.user, self.conf, catalog, {}, min_rating=invalid)

    def test_default_budget_can_be_reviewed_as_order_override(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['dishes'] = [catalog[0]['dishes'][1]]
        result = single_limit_alternatives({**self.user, 'budget':150}, {**self.conf, 'budget_paise':None}, catalog, {})
        self.assertEqual(result['status'], 'ALTERNATIVES')
        self.assertEqual((result['alternatives'][0]['current'], result['alternatives'][0]['proposed']), (15000, 20000))

    def test_restaurant_match_is_not_a_dish_match(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['name'] = 'Unique Kitchen'
        catalog[0]['dishes'] = [catalog[0]['dishes'][1]]
        result = single_limit_alternatives(self.user, {**self.conf, 'budget_paise':15000},
                                           catalog, {}, query='unique')
        self.assertEqual(result['status'], 'ALTERNATIVES')
        self.assertEqual(result['alternatives'][0]['dish_id'], 'b')
        self.assertEqual(result['alternatives'][0]['query_match'], 'restaurant')

    def test_cuisine_and_dish_query_are_both_required(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['name'] = 'Kitchen'
        catalog[0]['cuisine'] = 'Indian'
        catalog[0]['dishes'] = [catalog[0]['dishes'][1]]
        conf = {**self.conf, 'budget_paise':15000}
        allowed = single_limit_alternatives(self.user, conf, catalog, {}, query='b', cuisine='Indian')
        self.assertEqual(allowed['alternatives'][0]['query_match'], 'dish')
        self.assertEqual(single_limit_alternatives(self.user, conf, catalog, {}, query='b', cuisine='Italian')['status'], 'NO_ALTERNATIVE')

    def test_separate_dish_and_restaurant_filters_both_apply(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['name'] = 'Unique Kitchen'
        catalog[0]['cuisine'] = 'Indian'
        conf = {**self.conf, 'budget_paise':15000}
        result = single_limit_alternatives(self.user, conf, catalog, {},
            food_query='b', restaurant_query='unique', cuisine='Indian')
        self.assertEqual([item['dish_id'] for item in result['alternatives']], ['b'])
        self.assertEqual(single_limit_alternatives(self.user, conf, catalog, {},
            food_query='unique', restaurant_query='b')['status'], 'NO_ALTERNATIVE')
        self.assertEqual(single_limit_alternatives(self.user, conf, catalog, {},
            food_query='unsafe', restaurant_query='unique')['status'], 'NO_ALTERNATIVE')

    def test_whole_order_alternative_cannot_relax_per_dish_limit(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['dishes'] = [catalog[0]['dishes'][1]]
        conf = {**self.conf, 'budget_paise':15000, 'per_item_budget_paise':15000}
        result = single_limit_alternatives(self.user, conf, catalog, {}, food_query='b')
        self.assertEqual(result['status'], 'NO_ALTERNATIVE')
        self.assertEqual(result['alternatives'], [])

    def test_two_portions_use_full_quantity_for_budget_alternative(self):
        catalog = copy.deepcopy(self.catalog)
        catalog[0]['name'] = 'Kitchen'
        catalog[0]['dishes'] = [catalog[0]['dishes'][1]]
        result = single_limit_alternatives(self.user, {**self.conf, 'budget_paise':15000},
                                           catalog, {}, query='b', quantity=2)
        self.assertEqual(result['status'], 'ALTERNATIVES')
        self.assertEqual(result['alternatives'][0]['quantity'], 2)
        self.assertEqual(result['alternatives'][0]['proposed'], 40000)
        self.assertEqual(result['alternatives'][0]['total_paise'], 40000)
