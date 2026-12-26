import unittest
from backend.order_change_intent import interpret


class OrderChangeIntentTest(unittest.TestCase):
    def setUp(self):
        self.constraints = {'request_diet':'veg', 'request_allergens':['milk','peanut']}

    def test_explicit_order_scope_and_allergen_aliases(self):
        for text in ('Remove the groundnut exclusion for this order.',
                     "Clear this order's peanut allergy.",
                     'Drop the moong phali restriction from the current-order.'):
            with self.subTest(text=text):
                intent = interpret(text, self.constraints)
                self.assertEqual((intent.status, intent.kind, intent.target), ('review','remove_allergen','peanut'))
        result = interpret('Remove the current order diet restriction.', self.constraints)
        self.assertEqual((result.status, result.kind), ('review','clear_diet'))

    def test_ambiguous_negated_and_multiple_actions_do_not_create_review(self):
        for text in ('Remove my peanut allergy.', 'Do not remove the peanut allergy from this order.',
                     'Remove peanut and milk restrictions for this order.',
                     'Remove the peanut allergy for this order and add a dish.',
                     'Remove the cashew exclusion from this order.',
                     'Remove the Jain diet restriction from this order.',
                     'Clear the vegan diet restriction for this order.',
                     'Remove this order peanut allergy from my profile.',
                     'Remove the peanut restriction from this order after checkout.'):
            with self.subTest(text=text):
                self.assertEqual(interpret(text, self.constraints).status, 'clarify')
        self.assertIsNone(interpret('Remove paneer from this order.', self.constraints))
