import unittest
from tools.connected_scoped_reconciliation_acceptance import assert_basket, synthetic_inputs


class ScopedRunnerFixtureTest(unittest.TestCase):
    def test_independent_synthetic_basket_oracle(self):
        venues,dishes=synthetic_inputs()
        self.assertEqual(len(venues),1)
        self.assertEqual({d['sku'] for d in dishes},{'locked','old','unaffected','replacement','economy'})
        assignment={'first':'locked','second':'replacement','third':'unaffected'}
        assert_basket(assignment,{'locked':1,'replacement':1,'unaffected':1})
        assert_basket({'first':'locked','second':'economy','third':'economy'},
                      {'locked':1,'economy':2},preserve_unaffected=False)
        with self.assertRaises(AssertionError):
            assert_basket({'first':'locked','second':'economy','third':'economy'},
                          {'locked':1,'economy':2})
        with self.assertRaises(AssertionError):
            assert_basket({'first':'locked','second':'old','third':'unaffected'},
                          {'locked':1,'old':1,'unaffected':1})
        with self.assertRaises(AssertionError):
            assert_basket(assignment,{'locked':1,'replacement':1})
