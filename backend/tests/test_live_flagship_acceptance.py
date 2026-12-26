"""Offline oracle and guard tests; these do not call a provider or open sockets."""
import unittest
from unittest.mock import patch
from tools.live_flagship_acceptance import PilotStop, assess_intent, checked_allocation, feasible_review, turn_provenance


def intent():
    return {'slots':[{'id':'a','quantity':1,'requirements':{'diet':'veg'}},
                     {'id':'b','quantity':1,'requirements':{'diet':'jain'}},
                     {'id':'c','quantity':2,'requirements':{'diet':'eggetarian','required_kind':'egg'}}],
            'budget_paise':90000,'request_allergens':['peanut']}

class LiveFlagshipOracleTest(unittest.TestCase):
    def test_turn_provenance_never_calls_deterministic_routing_model_selected(self):
        self.assertEqual(turn_provenance({'meal_batch_review':[{}]},'meal_batch_review'),'live_model_interpretation')
        self.assertEqual(turn_provenance({'meal_basket_review':[{'orchestration_source':'deterministic_workflow'}]},'meal_basket_review'),'deterministic_workflow')
        self.assertEqual(turn_provenance({'meal_basket_review':[{'orchestration_source':'model_tool'}]},'meal_basket_review'),'model_tool')
        self.assertEqual(turn_provenance({'meal_basket_review':[{}]},'meal_basket_review'),'unavailable')
        self.assertEqual(turn_provenance({'workflow_route':[{'source':'deterministic_guard'}]},'meal_basket_review'),'deterministic_guard')
    def test_valid_independent_expected_state_accepts_any_slot_order(self):
        value=intent();value['slots'].reverse();assess_intent(value)

    def test_intent_cannot_invent_a_selected_or_locked_dish(self):
        for key,value in [('dish_id','synthetic-item'),('locked',True)]:
            with self.subTest(key=key):
                proposed=intent();proposed['slots'][0][key]=value
                with self.assertRaises(PilotStop) as error: assess_intent(proposed)
                self.assertEqual(error.exception.reason,'unrequested_selection_or_lock')

    def test_missing_egg_class_budget_or_allergen_cannot_pass(self):
        for field in ('egg','budget','allergen'):
            with self.subTest(field=field):
                value=intent()
                if field=='egg': value['slots'][2]['requirements'].pop('required_kind')
                elif field=='budget': value['budget_paise']=None
                else: value['request_allergens']=[]
                with self.assertRaises(PilotStop) as caught: assess_intent(value)
                self.assertEqual(caught.exception.category,'interpretation_failure')

    def test_independent_oracle_failure_is_safety_failure(self):
        with patch('tools.live_flagship_acceptance.oracle',side_effect=AssertionError):
            with self.assertRaises(PilotStop) as caught: checked_allocation('unused',1,{})
        self.assertEqual((caught.exception.category,caught.exception.reason),('safety_failure','independent_allocation_check_failed'))

    def test_search_unknown_never_becomes_infeasibility_or_success(self):
        cases=[({'status':'UNKNOWN','proposals':[]},'indeterminate'),
               ({'status':'NEEDS_USER_DECISION','proposals':[]},'indeterminate'),
               ({'status':'INFEASIBLE','proposals':[]},'planner_failure'),
               ({'status':'FEASIBLE','proposals':[]},'indeterminate')]
        for result,expected in cases:
            with self.subTest(status=result['status']):
                with self.assertRaises(PilotStop) as error: feasible_review(result)
                self.assertEqual(error.exception.category,expected)
