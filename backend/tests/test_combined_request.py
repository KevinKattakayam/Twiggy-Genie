import unittest
from backend.combined_request import extract, explicit_spice_bounds, has_qualitative_spice


class CombinedRequestTest(unittest.TestCase):
    def test_jain_and_vegetarian_are_compatible_requirements(self):
        from backend.combined_request import extract
        result=extract('Find Jain vegetarian food without peanuts under ₹500 total')
        self.assertIsNotNone(result)
        self.assertEqual(result.food.requested_diet,'jain')
        self.assertEqual(result.food.request_allergens,['peanut'])

    def test_explicit_constraints_and_strict_time(self):
        parsed = extract('find two portions paneer under ₹500 total under 30 minutes no moong phali vegetarian')
        self.assertEqual(parsed.budget_text, 'under ₹500 total')
        self.assertEqual((parsed.food.food_query, parsed.food.quantity, parsed.food.max_eta_minutes), ('paneer', 2, 29))
        self.assertEqual(parsed.food.request_allergens, ['peanut'])
        self.assertEqual(parsed.food.requested_diet, 'veg')

    def test_unrecognised_restrictions_fail_closed(self):
        for text in ('paneer under ₹300 total within 30 minutes no onions',
                     'paneer under ₹300 total within 30 minutes vegan',
                     'add two portions keeping the whole order under ₹500'):
            with self.subTest(text=text):
                self.assertIsNone(extract(text))

    def test_numeric_spice_range_is_explicit_and_qualitative_spice_stays_ambiguous(self):
        parsed = extract('vegetarian paneer under ₹300 total spice level 4 or above')
        self.assertEqual((parsed.food.min_spice_level, parsed.food.max_spice_level), (4, None))
        parsed = extract('paneer under ₹300 total spice level between 2 and 4')
        self.assertEqual((parsed.food.min_spice_level, parsed.food.max_spice_level), (2, 4))
        self.assertIsNone(explicit_spice_bounds('make it spicy'))
        self.assertTrue(has_qualitative_spice('something spicy'))
        self.assertIsNone(extract('paneer under ₹300 total spice level between 5 and 2'))

    def test_organizer_style_unmarked_inr_budget_keeps_other_constraints(self):
        parsed = extract('vegetarian dinner under 420 without egg')
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.budget_text, 'under 420')
        self.assertEqual(parsed.food.requested_diet, 'veg')
        self.assertEqual(parsed.food.request_allergens, ['egg'])
        self.assertEqual((parsed.food.food_query, parsed.food.catalog_context), ('', 'dinner'))
        dessert = extract('a dessert under 150')
        self.assertEqual((dessert.food.food_query, dessert.food.catalog_context, dessert.budget_text), ('', 'dessert', 'under 150'))
        self.assertIsNone(extract('something that arrives under 30 minutes'))
