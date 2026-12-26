"""OpenTelemetry API integration emits bounded attributes only."""
import unittest
from unittest.mock import patch
from backend import runtime_observability as telemetry


class Instrument:
    def __init__(self):self.measurements=[]
    def add(self,value,attributes):self.measurements.append((value,attributes))
    def record(self,value,attributes):self.measurements.append((value,attributes))


class Meter:
    def __init__(self):self.counter=Instrument();self.histogram=Instrument()
    def create_counter(self,*args,**kwargs):return self.counter
    def create_histogram(self,*args,**kwargs):return self.histogram


class Span:
    def __init__(self):self.events=[]
    def is_recording(self):return True
    def add_event(self,name,attributes):self.events.append((name,attributes))


class RuntimeOtelTest(unittest.TestCase):
    def setUp(self):
        self.old=telemetry._otel_instruments
        telemetry._otel_instruments=None
    def tearDown(self):telemetry._otel_instruments=self.old

    def test_opt_in_records_bounded_metrics_and_active_span_event(self):
        meter=Meter();span=Span()
        with patch.dict('os.environ',{'TWIGGY_OTEL_ENABLED':'1'}), \
             patch('opentelemetry.metrics.get_meter',return_value=meter), \
             patch('opentelemetry.trace.get_current_span',return_value=span):
            telemetry.observe('tool','private-prompt-and-invitation','untrusted',12_000_000)
        attrs={'twiggy.kind':'tool','twiggy.name':'other','twiggy.outcome':'failure'}
        self.assertEqual(meter.counter.measurements,[(1,attrs)])
        self.assertEqual(meter.histogram.measurements,[(12,attrs)])
        self.assertEqual(span.events,[('twiggy.runtime.call',{**attrs,'twiggy.duration_ms':12})])
        self.assertNotIn('private-prompt',repr(span.events))

    def test_disabled_never_requests_provider(self):
        with patch.dict('os.environ',{'TWIGGY_OTEL_ENABLED':'0'}), \
             patch('opentelemetry.metrics.get_meter',side_effect=AssertionError('must not configure')):
            telemetry.observe('provider','groq','success',5_000_000)

    def test_instrumentation_failure_does_not_break_application(self):
        with patch.dict('os.environ',{'TWIGGY_OTEL_ENABLED':'1'}), \
             patch('opentelemetry.metrics.get_meter',side_effect=RuntimeError('failed exporter')):
            telemetry.observe('provider','groq','success',5_000_000)

    def test_provider_span_does_not_record_exception_details(self):
        class Scope:
            def __enter__(self):return self
            def __exit__(self,*args):self.exit_args=args
        class Tracer:
            def __init__(self):self.scope=Scope();self.arguments=None
            def start_as_current_span(self,*args,**kwargs):
                self.arguments=(args,kwargs);return self.scope
        tracer=Tracer()
        with patch.dict('os.environ',{'TWIGGY_OTEL_ENABLED':'1'}), \
             patch('opentelemetry.trace.get_tracer',return_value=tracer):
            with self.assertRaisesRegex(ValueError,'private failure'):
                with telemetry.provider_span('unrecognized-provider'):
                    raise ValueError('private failure')
        self.assertEqual(tracer.scope.exit_args,(None,None,None))
        self.assertEqual(tracer.arguments[1]['attributes'],{'twiggy.provider':'other'})
        self.assertFalse(tracer.arguments[1]['record_exception'])
