import unittest
from backend.food_continuation import extract, unambiguous
from backend.food_continuation import extract_constrained_discovery, portion_answer


class FoodContinuationTest(unittest.TestCase):
    def test_named_browse_and_explicit_portion_answer(self):
        scope=extract_constrained_discovery('Show Sea Garden Noodles for three people.')
        self.assertEqual((scope.food_query,scope.quantity),('Sea Garden Noodles',3))
        self.assertEqual(portion_answer('I mean three portions.'),3)
        for message in ('three', 'I mean three portions if available.', 'not three portions'):
            self.assertIsNone(portion_answer(message))
        for message in ('Sea Garden Noodles without soy for three',
                        'Add Sea Garden Noodles for three', 'Sea Garden Noodles for 21'):
            self.assertIsNone(extract_constrained_discovery(message))

    def test_broad_diet_discovery_does_not_search_for_the_word_dishes(self):
        for message in ('Show Jain dishes','Find vegetarian food','search for veg options'):
            with self.subTest(message=message):
                intent=extract_constrained_discovery(message)
                self.assertIsNotNone(intent)
                self.assertEqual(intent.food_query,'')

    def test_constrained_read_only_frame_requires_complete_supported_text(self):
        intent=extract_constrained_discovery('find vegetarian golden lentil millet from sample kitchen without soy')
        self.assertEqual((intent.food_query,intent.restaurant_query,intent.requested_diet,intent.request_allergens),
                         ('golden lentil millet','sample kitchen','veg',['soy']))
        for message in ('find vegan noodles without soy','find vegetarian noodles under 300 without soy',
                        'find vegetarian noodles without soy and peanuts','add vegetarian noodles without soy',
                        'find vegetarian spicy noodles without soy','find jain noodles without mystery'):
            with self.subTest(message=message):
                self.assertIsNone(extract_constrained_discovery(message))

    def test_supported_literal_shapes(self):
        intent = extract('vegetarian paneer under ₹300 total')
        self.assertEqual((intent.food_query, intent.restaurant_query, intent.requested_diet), ('paneer', '', 'veg'))
        intent = extract('paneer from sample spice kitchen, ₹200 per dish and ₹500 total')
        self.assertEqual((intent.food_query, intent.restaurant_query), ('paneer', 'sample spice kitchen'))

    def test_extra_requirements_and_ambiguous_names_fail_closed(self):
        for text in ('paneer under ₹300 total gluten free', 'paneer without peanut under ₹300 total',
                     'spicy paneer under ₹300 total', 'add 2 portions under ₹500 total',
                     'two paneer under ₹500 total', 'paneer for two under ₹500 total',
                     'dairy free paneer under ₹300 total', 'low calorie paneer under ₹300 total',
                     'a couple paneer under ₹300 total'):
            with self.subTest(text=text):
                self.assertIsNone(extract(text))
        intent = extract('paneer under ₹300 total')
        catalog = [{'name':'Paneer Kitchen', 'city':'Pune'}]
        self.assertFalse(unambiguous(intent, {'city':'Pune'}, catalog))
        self.assertTrue(unambiguous(intent, {'city':'Mumbai'}, catalog))
