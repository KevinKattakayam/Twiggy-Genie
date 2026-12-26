"""Offline provider-contract tests; synthetic fixtures, no live inference."""
import unittest
from pydantic import ValidationError
from backend import genie, meal_intent

class MealContractTest(unittest.TestCase):
    def test_new_slots_with_inline_requirements_get_unique_server_ids(self):
        raw=[{'operation':'add_slot','quantity':1,'requirements':{'diet':'veg'}},
             {'operation':'add_slot','quantity':1,'requirements':{'diet':'jain','allergens':['peanuts']}},
             {'operation':'add_slot','quantity':2,'requirements':{'diet':'eggetarian','required_kind':'egg'}}]
        operations=genie.normalize_meal_operations(raw,[],0,'three meals')
        self.assertEqual([x['operation'] for x in operations],['add_slot','set_requirements']*3)
        self.assertEqual([operations[i]['quantity'] for i in (0,2,4)],[1,1,2])
        ids=[operations[i]['slot_id'] for i in (0,2,4)]
        self.assertEqual(len(set(ids)),3)
        self.assertEqual([operations[i]['slot_id'] for i in (1,3,5)],ids)
        self.assertEqual(operations[3]['requirements']['allergens'],['peanut'])
        self.assertEqual(operations[5]['requirements']['required_kind'],'egg')
        self.assertTrue(all('slot_id' not in item for item in raw))

    def test_precise_safe_rejection_categories(self):
        cases=[({'operation':'add_slot'},'missing_required_field','quantity'),
               ({'operation':'add_slot','quantity':0},'invalid_quantity','quantity'),
               ({'operation':'dance','slot_id':'x'},'unsupported_operation','operation'),
               ({'operation':'set_quantity','slot_id':'missing','quantity':2},'invalid_slot_reference','slot_id'),
               ({'operation':'add_slot','quantity':1,'requirements':{'diet':'unknown'}},'unsupported_diet','requirements.diet'),
               ({'operation':'add_slot','quantity':1,'requirements':{'required_kind':'unknown'}},'invalid_dish_class','requirements.required_kind'),
               ({'operation':'add_slot','quantity':1,'requirements':{'diet':'veg','required_kind':'egg'}},'invalid_operation_or_conflicting_requirements','requirements'),
               ({'operation':'add_slot','quantity':1,'requirements':{'allergens':'peanut'}},'invalid_allergens','requirements.allergens')]
        for operation,reason,field in cases:
            with self.subTest(reason=reason):
                try: genie.normalize_meal_operations([operation],[],0,'meals')
                except (ValueError,ValidationError) as error:
                    self.assertEqual(genie.meal_validation_details(error,'operation'),(reason,field))
                else: self.fail('Invalid operation was accepted')

    def test_shared_budget_validation_is_classified(self):
        operations=genie.normalize_meal_operations([{'operation':'add_slot','quantity':1}],[],0,'meal')
        with self.assertRaises(ValidationError) as caught:
            meal_intent.BatchEdit.model_validate({'expected_revision':0,'expected_cart_version':0,'operations':operations,'budget_paise':'not-money'})
        self.assertEqual(genie.meal_validation_details(caught.exception,'batch'),('invalid_budget','budget_paise'))
