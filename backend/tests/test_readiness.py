import json
from pathlib import Path
import tempfile
import unittest
from evals.harness import Outcome, run
from tools.inspect_data import inspect

class ReadinessTest(unittest.TestCase):
    def test_json_inventory_reports_missing_null_and_types_without_values(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'input.json'
            path.write_text(json.dumps([{'diet':'SENSITIVE-EXAMPLE','allergens':None,'flag':True},{'diet':None,'count':2}]))
            report=inspect(path)
            self.assertEqual(report['collections']['$']['records'],2)
            fields=report['collections']['$']['fields']
            self.assertEqual(fields['allergens']['missing'],1)
            self.assertEqual(fields['allergens']['null'],1)
            self.assertEqual(fields['flag']['types'],{'boolean':1})
            self.assertNotIn('SENSITIVE-EXAMPLE',json.dumps(report))

    def test_nested_collections_are_counted(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'nested.json'
            path.write_text(json.dumps({'stores':[{'menu':[{'allergens':None},{'allergens':[]}]}]}))
            report=inspect(path)['collections']['$.stores.menu']
            self.assertEqual(report['records'],2)
            self.assertEqual(report['fields']['allergens']['types'],{'null':1,'array':1})

    def test_csv_blank_is_not_confused_with_json_null(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'input.csv'; path.write_text('name,allergens\nitem,\nother,peanut\n')
            fields=inspect(path)['collections']['$']['fields']
            self.assertEqual(fields['allergens']['blank_strings'],1)
            self.assertEqual(fields['allergens']['null'],0)

    def test_eval_reports_unknown_values_and_measured_averages(self):
        class Adapter:
            def load_intents(self, source): return [1,2]
            def run_and_judge(self, value): return Outcome(value==1, None, value, None)
        result=run(Adapter(),'unused')
        self.assertEqual(result['intent_count'],2)
        self.assertEqual(result['task_success']['average'],0.5)
        self.assertEqual(result['tool_calls']['average'],1.5)
        self.assertEqual(result['cost_usd']['unknown'],2)
        self.assertIsNone(result['constraint_violation']['average'])

    def test_eval_failures_and_blockers_remain_indeterminate(self):
        from evals.harness import EvaluationBlocked, BackendFailure
        class Adapter:
            def load_intents(self, source): return [0,1,2,3]
            def run_and_judge(self, value):
                if value == 0: raise EvaluationBlocked('private')
                if value == 1: raise BackendFailure('private')
                if value == 2: raise RuntimeError('private')
                return Outcome(False,False,1,None)
        result = run(Adapter(),'unused')
        self.assertEqual(result['outcomes'],{'blocked':1,'backend_failure':1,'evaluator_failure':1,'agent_failure':1,'success':0,'indeterminate':0})
        self.assertEqual(result['task_success']['known'],1)
        self.assertNotIn('private',json.dumps(result))

    def test_readiness_does_not_create_database_after_storage_loss(self):
        from unittest.mock import patch
        from backend import app
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'missing.sqlite3'
            with patch.object(app, 'DB', str(path)):
                self.assertEqual(app.ready().status_code, 503)
            self.assertFalse(path.exists())

    def test_readiness_rejects_missing_migrated_recovery_table(self):
        import sqlite3
        from unittest.mock import patch
        from backend import app
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'app.sqlite3'
            with patch.object(app, 'DB', str(path)):
                app.setup()
                self.assertEqual(app.ready(), {'status':'ready'})
                with sqlite3.connect(path) as db:
                    db.execute('DROP TABLE cart_recovery_scope')
                self.assertEqual(app.ready().status_code, 503)

if __name__ == '__main__': unittest.main()

class EvaluationClassificationTest(unittest.TestCase):
    def test_malformed_outcomes_are_evaluator_errors_and_do_not_abort_run(self):
        from evals.harness import Outcome, run

        class Adapter:
            def load_intents(self, source):
                return range(5)

            def run_and_judge(self, intent):
                return [
                    Outcome(True, False, 1, None),
                    {'success': True},
                    Outcome('yes', False, 1, None),
                    Outcome(True, False, 1, None, 'blocked'),
                    Outcome(False, False, 2, None),
                ][intent]

        report = run(Adapter(), 'synthetic')
        self.assertEqual(report['outcomes']['success'], 1)
        self.assertEqual(report['outcomes']['agent_failure'], 1)
        self.assertEqual(report['outcomes']['evaluator_failure'], 3)
        self.assertEqual(report['intent_count'], 5)
        self.assertEqual(report['task_success']['known'], 2)
        self.assertEqual(report['task_success']['average'], 0.5)
