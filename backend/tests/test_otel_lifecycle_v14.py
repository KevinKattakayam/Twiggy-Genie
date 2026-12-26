"""An actual local outbox iteration exports bounded lifecycle telemetry."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def sdk_available():
    try:return importlib.util.find_spec('opentelemetry.sdk') is not None
    except ModuleNotFoundError:return False


_SCRIPT=r'''
from backend import otel_local_export,order_lifecycle_outbox
from backend.tests.test_order_lifecycle_outbox_v9 import OrderLifecycleOutboxTest
fixture=OrderLifecycleOutboxTest('test_transactional_placement_cancel_and_ordered_local_projection')
fixture.setUp()
try:
    provider=otel_local_export.configure()
    try:
        result=order_lifecycle_outbox.run_once(fixture.db,'synthetic-worker')
        assert result['status']=='DONE'
    finally:provider.shutdown()
finally:fixture.tearDown()
'''


@unittest.skipUnless(sdk_available(),'Optional OpenTelemetry SDK not installed')
class LifecycleTelemetryTest(unittest.TestCase):
    def test_outbox_worker_exports_bounded_trace_and_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            env={**os.environ,'TWIGGY_OTEL_ENABLED':'1','TWIGGY_OTEL_EXPORT_DIRECTORY':directory,
                 'TWIGGY_OTEL_METRIC_INTERVAL_SECONDS':'1','PYTHONDONTWRITEBYTECODE':'1'}
            result=subprocess.run([sys.executable,'-c',_SCRIPT],env=env,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stderr)
            files=list(Path(directory).iterdir());self.assertEqual(len(files),2)
            traces=next(p for p in files if p.name.startswith('twiggy-traces-')).read_text()
            metrics=next(p for p in files if p.name.startswith('twiggy-metrics-')).read_text()
            spans=[json.loads(x) for x in traces.splitlines()]
            points=[json.loads(x) for x in metrics.splitlines()]
            self.assertTrue(any(x['name']=='twiggy.lifecycle.run' and x['attributes']=={'twiggy.lifecycle':'order_outbox'} for x in spans))
            self.assertTrue({'twiggy.lifecycle.runs','twiggy.lifecycle.duration'} <= {x['name'] for x in points})
            self.assertNotIn('synthetic-worker',traces+metrics)
            self.assertNotIn('operation_id',traces+metrics)
