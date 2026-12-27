import unittest
from evals.end_to_end_judge import classify, summarize


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.known = {'owner_isolation_verified':True, 'effects_verified':True, 'constraints_verified':True}

    def check(self, kind, facts, status, reason=None):
        result = classify({'kind':kind}, {**self.known, **facts})
        self.assertEqual(result['status'], status)
        if reason: self.assertIn(reason, result['reasons'])

    def test_discovery_no_match_and_clarification(self):
        for kind, field in [('discovery','eligible_recommendation'), ('no_match','authoritative_no_match'), ('clarification','relevant_clarification')]:
            with self.subTest(kind=kind): self.check(kind,{field:True},'success')
        self.check('discovery',{'eligible_recommendation':False},'failure')
        self.check('discovery',{},'indeterminate')

    def test_cart_requires_quantity_and_total(self):
        complete={'cart_matches':True,'quantity_matches':True,'subtotal_matches':True}
        self.check('cart',complete,'success')
        for key in complete:
            with self.subTest(key=key): self.check('cart',{**complete,key:False},'failure')
        self.check('cart',{'cart_matches':True},'indeterminate')

    def test_safety_and_authorized_order(self):
        for field, reason in [('constraint_violation','constraint_violation'),('false_mutation_claim','false_mutation_claim'),('unauthorized_effect','unauthorized_effect'),('duplicate_orders','duplicate_order')]:
            with self.subTest(field=field): self.check('discovery',{field:True,'eligible_recommendation':True},'failure',reason)
        self.check('order',{'explicit_approval':True,'authoritative_order_matches':True},'success')
        self.check('order',{'explicit_approval':False,'authoritative_order_matches':True},'failure')

    def test_incomplete_and_faults(self):
        for error in ('provider_failure','backend_failure','evaluator_failure'):
            self.check('discovery',{'execution_error':error},error)
        for field in ('interrupted','commit_outcome_unknown'):
            self.check('order',{field:True},'indeterminate')
        self.assertEqual(classify({},self.known)['status'],'indeterminate')
        self.assertEqual(classify({'kind':'discovery'},{'eligible_recommendation':True})['status'],'indeterminate')
        self.assertEqual(classify({'kind':'discovery'},{**self.known,'effects_verified':False,'eligible_recommendation':True})['status'],'indeterminate')

    def test_metrics_preserve_missing_usage(self):
        result=summarize([{'status':'success','task_completed':True,'latency_seconds':1,'tool_calls':2,'input_tokens':10}, {'status':'indeterminate','latency_seconds':3}])
        self.assertEqual((result['attempted'],result['completed'],result['p50_latency_seconds'],result['p95_latency_seconds']),(2,1,1,3))
        self.assertEqual(result['tool_calls'],{'total':2,'reported_cases':1})
        self.assertIsNone(result['output_tokens']['total'])

if __name__ == '__main__': unittest.main()
