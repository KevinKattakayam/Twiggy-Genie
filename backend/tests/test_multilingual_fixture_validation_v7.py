"""Corpus integrity and non-authorizing synthetic provider-proposal checks."""
import unittest
from backend import multilingual_draft
from evals.multilingual_fixture_validation_v7 import summary

class MultilingualFixtureValidationTest(unittest.TestCase):
    def test_all_pairs_and_held_out_inventory(self):
        result=summary()
        self.assertEqual(result['development'],{'conversation_pairs':12,'conversations':24,'provider_fixture_turns':48})
        self.assertEqual(result['held_out'],{'conversation_pairs':4,'conversations':8,'provider_fixture_turns':16})
    def test_invented_evidence_or_checkout_authorization_are_rejected(self):
        message='Kripya abhi intazaar karo.'
        for proposal in ({'requirements':[{'field':'diet','value':'jain','evidence':'not present'}]},
                         {'requirements':[], 'checkout_authorized':True}):
            with self.subTest(proposal=proposal),self.assertRaises(ValueError):
                multilingual_draft.review_draft(message,proposal,revision=1)
