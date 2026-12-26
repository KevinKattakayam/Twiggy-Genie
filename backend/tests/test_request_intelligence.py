"""Independent examples of request provenance and policy intersection."""
import unittest

from pydantic import ValidationError
from backend import food_continuation, request_intelligence as ri


class RequestIntelligenceTest(unittest.TestCase):
    def setUp(self):
        self.user = {'diet':'veg', 'allergens':['peanuts'], 'budget':500}
        self.conf = {'request_diet':None, 'request_allergens':['milk'], 'budget_paise':None,
                     'per_item_budget_paise':None, 'min_spice_level':2, 'max_spice_level':4,
                     'max_eta_minutes':35, 'spice_required':False}

    def requirement(self, field, value, **kwargs):
        return ri.Requirement(field=field, value=value, scope='request', source='conversation',
                              review='unreviewed', revision=1, **kwargs)

    def compose(self, *requirements, unresolved=None):
        return ri.compose(self.user, self.conf, ri.RequestState(revision=1,
                          requirements=list(requirements), unresolved=unresolved or []))

    def test_account_order_and_request_constraints_are_intersected(self):
        out=self.compose(self.requirement('diet','jain'), self.requirement('allergens',['soy']),
                         self.requirement('max_spice_level',3), self.requirement('max_eta_minutes',25),
                         self.requirement('budget_paise',30000), self.requirement('budget_scope','food_subtotal'))
        self.assertEqual(out['status'],'READY')
        self.assertEqual(out['diet_requirements'],['jain','veg'])
        self.assertEqual(out['allergens'],['milk','peanut','soy'])
        self.assertEqual((out['min_spice_level'],out['max_spice_level']), (2,3))
        self.assertEqual((out['max_eta_minutes'],out['budget_paise']), (25,30000))
        self.assertEqual(self.conf['request_allergens'],['milk'])

    def test_budget_scope_unknown_and_unresolved_are_not_verified(self):
        out=self.compose(self.requirement('budget_paise',10000),unresolved=['quantity'])
        self.assertEqual(out['status'],'NEEDS_USER_DECISION')
        self.assertEqual(out['unresolved'],['budget_scope','quantity'])
        self.assertEqual(out['budget_paise'],50000)

    def test_jain_veg_and_egg_classes_are_not_interchangeable(self):
        out=self.compose(self.requirement('required_kind','egg'))
        self.assertEqual(out['status'],'REJECTED')
        self.assertIn('dish_class_conflicts_with_diet',out['conflicts'])
        self.user['diet']='eggetarian'
        self.assertEqual(self.compose(self.requirement('required_kind','egg'))['status'],'READY')
        self.assertEqual(self.compose(self.requirement('diet','jain'),self.requirement('required_kind','egg'))['status'],'REJECTED')

    def test_conflicts_are_deterministic_and_soft_preferences_do_not_relax_rules(self):
        out=self.compose(self.requirement('min_spice_level',5),
                         self.requirement('max_spice_level',1),
                         self.requirement('cuisine','coastal',hard=False))
        self.assertEqual(out['conflicts'],['incompatible_spice_range'])
        self.assertEqual(out['preferences'][0]['value'],'coastal')
        self.assertEqual(out['diet_requirements'],['veg'])

    def test_order_budget_overrides_account_default_like_commerce(self):
        self.conf['budget_paise']=70000
        self.assertEqual(self.compose()['budget_paise'],70000)

    def test_strict_types_and_future_provenance_rejected(self):
        for field,value in [('quantity',True),('quantity',0),('diet','vegan'),('allergens',[''])]:
            with self.subTest(field=field,value=value), self.assertRaises(ValidationError):
                self.requirement(field,value)
        with self.assertRaises(ValidationError):
            ri.RequestState(revision=1,requirements=[self.requirement('diet','veg',).model_copy(update={'revision':2})])

    def test_existing_continuation_records_assumed_quantity(self):
        state=ri.from_food_continuation(food_continuation.FoodContinuation(requested_diet='jain'),3)
        self.assertEqual(state.revision,3)
        self.assertIn('quantity_provenance',state.unresolved)
        self.assertTrue(all(x.scope=='request' and x.review=='unreviewed' for x in state.requirements))

    def test_clarification_targets_decision_without_blocking_discovery(self):
        result=ri.clarification(self.compose(self.requirement('budget_paise',10000)))
        self.assertEqual(result['reason'],'budget_scope')
        self.assertEqual(result['blocks'],['selection'])
        self.assertIn('whole',result['question'])
        self.assertEqual(ri.clarification(self.compose())['status'],'NONE')
        conflict=self.compose(self.requirement('required_kind','egg'))
        self.assertEqual(ri.clarification(conflict)['reason'],'conflicting_requirements')


if __name__ == '__main__': unittest.main()
