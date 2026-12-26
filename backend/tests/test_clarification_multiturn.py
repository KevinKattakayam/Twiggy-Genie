import unittest
from pathlib import Path

from evals.clarification_multiturn import relevant_question, run_case


class ClarificationMultiturnTest(unittest.TestCase):
    def test_question_must_address_the_requested_ambiguity(self):
        self.assertTrue(relevant_question({'text':[{'text':'Is that for the whole order or each dish?'}]},'budget'))
        self.assertFalse(relevant_question({'text':[{'text':'Would you like to place an order?'}]},'budget'))
        self.assertTrue(relevant_question({'text':[{'text':'Which cart item should I change?'}]},'quantity'))
        self.assertFalse(relevant_question({'text':[{'text':'Which restaurant is open?'}]},'quantity'))

    def test_live_only_case_is_not_a_demo_success(self):
        result=run_case('http://unused','demo','provider_discovery_followup',Path('/unused'),1)
        self.assertEqual(result['status'],'not_executed')
        self.assertEqual(result['turns'],[])


if __name__=='__main__': unittest.main()
