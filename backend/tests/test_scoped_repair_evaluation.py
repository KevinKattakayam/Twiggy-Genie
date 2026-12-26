import unittest
from evals.scoped_repair_comparison import run


class ScopedRepairEvaluationTest(unittest.TestCase):
    def test_synthetic_cases_against_independent_enumerator(self):
        report=run()
        self.assertEqual(len(report['cases']),16)
        self.assertEqual(report['summary']['preservation_exhaustive']['feasible'],13)
        self.assertEqual(report['summary']['previous_bounded']['feasible'],13)
        self.assertEqual(report['summary']['scoped_bounded']['violations'],0)
        self.assertEqual(report['best_alternative_vs_exhaustive'],{'ties':13,'losses':0,'wins':0})
        self.assertEqual(report['checked_combinations'],report['candidate_combinations'])
        self.assertEqual(report['complete_searches'],16)
        self.assertGreater(report['pareto_complete_compared'],0)
        self.assertEqual(report['pareto_exact_matches'],report['pareto_complete_compared'])
        for case in report['cases']:
            self.assertTrue(all(option['violations']==0 for option in case['alternatives']))
            self.assertTrue(all(option['violations']==0 for option in case['hybrid_results'].values()))
            if case['hybrid_exact_frontier_match'] is not None:
                self.assertTrue(case['hybrid_exact_frontier_match'])
