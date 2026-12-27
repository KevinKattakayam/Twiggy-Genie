import unittest
from backend.budget_intent import interpret_budget


class BudgetIntentTest(unittest.TestCase):
    def test_scoped_currency_and_strict_bounds(self):
        for message, whole, item in [
            ('Keep the total under ₹300.', 29999, None),
            ('Each dish should be at most ₹200.', None, 20000),
            ('₹200 each, but ₹500 for everything.', 50000, 20000),
            ('Make the total limit ₹600.', 60000, None),
            ('Set the whole order at Rs 1,250.50', 125050, None),
            ('At most 250 rupees per portion', None, 25000),
        ]:
            with self.subTest(message=message):
                result = interpret_budget(message)
                self.assertEqual((result.status, result.budget_paise, result.per_item_budget_paise), ('review', whole, item))

    def test_ambiguous_or_malformed_values_never_create_review(self):
        for message in ('Keep it under ₹300', 'raise total by ₹100', '₹1,23 total',
                        '₹500 total and 200 per dish', '₹200 total or ₹300 each',
                        "Don't change the total ₹300", 'not under ₹300 total', 'under ₹0 total', 'at least ₹200 each'):
            with self.subTest(message=message):
                self.assertEqual(interpret_budget(message).status, 'clarify')
        self.assertIsNone(interpret_budget('show the menu'))
        self.assertTrue(interpret_budget('Please remove the per-dish budget').clear_per_item_budget)
        self.assertEqual(interpret_budget('remove the whole order budget').reason, 'whole_removal_unsupported')

    def test_pending_scope_and_mixed_requests_are_non_authorizing(self):
        from backend.budget_intent import pending_is_valid, scope_answer
        pending = interpret_budget('Keep it under ₹300')
        self.assertEqual((pending.status, pending.reason, pending.pending_amount_paise), ('clarify', 'scope_needed', 29999))
        self.assertEqual(scope_answer('the total please'), 'whole')
        self.assertEqual(scope_answer('The budget is for the entire order.'), 'whole')
        self.assertEqual(scope_answer('The total budget.'), 'whole')
        self.assertEqual(scope_answer('The per item budget.'), 'item')
        self.assertEqual(scope_answer('I meant for each portion.'), 'item')
        self.assertEqual(scope_answer('per dish'), 'item')
        self.assertIsNone(scope_answer('yes'))
        self.assertIsNone(scope_answer('The budget is for the whole order, without peanuts.'))
        self.assertIsNone(scope_answer('It is for the whole order or per dish.'))
        self.assertIsNone(scope_answer('For each person.'))
        self.assertEqual(scope_answer('cancel'), 'cancel')
        self.assertTrue(pending_is_valid({'uid':1, 'expires_at':5.0}, 1, 4.9))
        self.assertFalse(pending_is_valid({'uid':1, 'expires_at':5.0}, 1, 5.0))
        self.assertFalse(pending_is_valid({'uid':1, 'expires_at':5.0}, 2, 4.9))
        for text, total, item in [('vegetarian paneer under ₹300 total', 29999, None),
                ('paneer from kitchen, ₹200 per dish and ₹500 total', 50000, 20000),
                ('add 2 portions, keeping the whole order under ₹500', 49999, None)]:
            with self.subTest(text=text):
                result = interpret_budget(text)
                self.assertEqual((result.status, result.budget_paise, result.per_item_budget_paise, result.continuation_required),
                                 ('review', total, item, True))

    def test_unmarked_amount_is_inr_only_with_explicit_budget_operator(self):
        for message, amount in [('under 350 total', 34999), ('up to 500 for everything', 50000),
                                ('less than 250 per dish', 24999)]:
            with self.subTest(message=message):
                result = interpret_budget(message)
                self.assertEqual(result.status, 'review')
                self.assertIn(amount, (result.budget_paise, result.per_item_budget_paise))
        from backend.combined_request import extract
        mixed = extract('vegetarian dinner under 420 without egg')
        pending = interpret_budget(mixed.budget_text)
        self.assertEqual((pending.status, pending.reason, pending.pending_amount_paise,
                          pending.continuation_required), ('clarify', 'scope_needed', 41999, False))
        self.assertIsNone(interpret_budget('arrives in 30 minutes'))
        self.assertIsNone(interpret_budget('find paneer under 15 minutes'))
        self.assertIsNone(interpret_budget('add 2 portions'))
        self.assertIsNone(interpret_budget("don't add the meal"))
        self.assertIsNone(interpret_budget('find a dish without soy'))
        self.assertEqual(interpret_budget("don't change my budget").reason,'unsupported_change')
        self.assertEqual(interpret_budget('not under ₹300 total').reason,'unsupported_change')
