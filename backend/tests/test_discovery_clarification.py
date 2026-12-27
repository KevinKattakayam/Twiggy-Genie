from pathlib import Path
import tempfile
import time
import unittest

from backend import chat_continuation, discovery_clarification as clarification, proposals
from backend.dev_api import connect
from backend.food_continuation import FoodContinuation
from backend.tests.test_request_checkpoint import make_db


class DiscoveryClarificationTest(unittest.TestCase):
    def test_budget_scope_must_stay_open_if_it_can_affect_a_later_quantity(self):
        criteria = FoodContinuation(quantity=1, budget_paise=30000, budget_scope='unknown')
        cart = {'items':[], 'constraints':{'budget_paise':30001}}
        unchanged, reasons = clarification.assess(criteria, [], cart)
        self.assertEqual(unchanged.budget_scope, 'unknown')
        self.assertEqual(reasons, ['budget_scope'])
        cart['constraints']['budget_paise'] = 30000
        narrowed, reasons = clarification.assess(criteria, ['allergens'], cart)
        self.assertEqual(narrowed.budget_scope, 'food_subtotal')
        self.assertEqual(reasons, ['allergens'])

    def test_hinglish_answer_cannot_relax_unrelated_restrictions(self):
        criteria = FoodContinuation(food_query='lentil', quantity=2, request_allergens=['milk'],
                                    requested_diet='jain', budget_paise=20001, budget_scope='unknown')
        pending = clarification.PendingDiscovery(criteria=criteria, unresolved=['budget_scope'],
            fingerprint='test', deadline=100.0, language=clarification.language_for('mujhe lentil chahiye'))
        self.assertIn('poore order', clarification.question(pending))
        self.assertIsNone(clarification.answer(pending, 'har dish ka, allow milk', known_allergens=set()))
        resolved, reasons = clarification.answer(pending, 'har dish ka', known_allergens=set())
        self.assertEqual(resolved.model_dump(), criteria.model_dump() | {'budget_scope':'per_item'})
        self.assertEqual(reasons, [])

    def test_owner_context_and_answers_are_invalid_after_authoritative_change(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/'test.sqlite')
            make_db(path)
            with connect(path) as db:
                db.executemany(
                    'INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                    [(1,'veg','[]','Mysuru',500), (2,'veg','[]','Mysuru',500)],
                )
            fingerprint = proposals.clarification_fingerprint(path, 1)
            pending = clarification.PendingDiscovery(criteria=FoodContinuation(food_query='lentil', spice_required=True),
                unresolved=['qualitative_spice'], fingerprint=fingerprint, deadline=time.time()+180, language='hi')
            history = [{'role':'assistant', 'content':clarification.question(pending)}]
            saved = chat_continuation.capture({'pending_discovery':pending}, fingerprint)
            chat_continuation.save(path, 1, 0, history, intent=saved, expected_fingerprint=fingerprint)
            self.assertEqual(chat_continuation.load(path, 1)['intent'].discovery, pending)
            self.assertIsNone(chat_continuation.load(path, 2)['intent'].discovery)
            with connect(path) as db:
                db.execute("UPDATE users SET allergens='[\"milk\"]' WHERE id=1")
            self.assertIsNone(chat_continuation.load(path, 1)['intent'].discovery)
