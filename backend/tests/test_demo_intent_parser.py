import unittest

from backend.demo_intent import explicit_allergen_request, literal_cuisine_query, literal_food_query, literal_restaurant_query


class DemoIntentParserTest(unittest.TestCase):
    def test_literal_dish_frames_preserve_the_food_name(self):
        self.assertEqual(literal_food_query('I want prawn curry'), 'prawn curry')
        self.assertEqual(literal_food_query('Could I get pumpkin stew?'), 'pumpkin stew')
        self.assertEqual(literal_food_query('Could I get some paneer tikka?'), 'paneer tikka')

    def test_unsupported_constraints_do_not_get_dropped_from_search(self):
        self.assertIsNone(literal_food_query('I want something spicy under ₹300'))
        self.assertIsNone(literal_food_query('I want prawn curry, I am allergic to shellfish'))

    def test_cuisine_is_kept_separate_and_only_from_explicit_cuisine_syntax(self):
        self.assertEqual(literal_cuisine_query('Browse Italian cuisine'), 'italian')
        self.assertEqual(literal_cuisine_query('I want South Indian cuisine'), 'south indian')
        self.assertIsNone(literal_cuisine_query('show me food'))
        self.assertIsNone(literal_cuisine_query('something from Royal Chinese Kitchen'))
        self.assertIsNone(literal_cuisine_query('Chinese food under ₹300'))
        self.assertIsNone(literal_cuisine_query('Chinese food in 30 minutes'))

    def test_explicit_allergy_wording_is_retained_for_saved_constraint_check(self):
        self.assertEqual(explicit_allergen_request('Italian cuisine, allergy to sesame'), 'sesame')
        self.assertEqual(explicit_allergen_request('Chinese cuisine; allergy to groundnut'), 'groundnut')
        self.assertIsNone(explicit_allergen_request('Chinese food please'))
        self.assertIsNone(explicit_allergen_request('Italian cuisine, allergy to sesame and egg'))

    def test_named_restaurant_requires_explicit_from_or_at_relation(self):
        self.assertEqual(literal_restaurant_query('Show the menu at Amber Lantern 42'), 'amber lantern 42')
        self.assertEqual(literal_restaurant_query('Show me options at Green House 20'), 'green house 20')
        self.assertEqual(literal_restaurant_query('Order food from Mélange & Sons, whatever they recommend'),
                         'mélange & sons')
        self.assertEqual(literal_restaurant_query('Show the menu at सुरभि भोजनालय'), 'सुरभि भोजनालय')
        self.assertIsNone(literal_restaurant_query('Amber Lantern 42 recommends dinner'))
        self.assertIsNone(literal_restaurant_query('Order from Amber Lantern 42, no peanuts'))
        self.assertIsNone(literal_restaurant_query('Order from Amber Lantern 42 without peanuts'))
        self.assertIsNone(literal_restaurant_query('Order from Amber Lantern 42 if it is open'))


if __name__ == '__main__':
    unittest.main()
