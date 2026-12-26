"""Explicit private OpenTelemetry SDK trace and metric file export.

Disabled by default. Exports only allowlisted names and bounded attributes to
an operator-selected local directory; never URLs, prompts, credentials, model
responses, exceptions, resource attributes, or arbitrary metric labels.
"""
import json
import math
import os
import secrets
import threading
from importlib import metadata
from backend import order_evidence_export

_SPANS={
    'twiggy.http.request':{'twiggy.method':{'GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD','OTHER'},
                           'twiggy.category':{'mcp','health','evaluation_token','group','chat','genie','api','other'}},
    'twiggy.provider.call':{'twiggy.provider':{'groq','openai','demo','other'}},
    'twiggy.mcp.call':{'twiggy.tool':{'search_restaurants','get_menu','add_to_cart','view_cart','preview_order','place_order','track_order','cancel_order','other'}},
    'twiggy.lifecycle.run':{'twiggy.lifecycle':{'order_outbox','cart_reconciliation','other'}},
}
_RUNTIME={'twiggy.kind':{'provider','tool'},
          'twiggy.name':{'groq','openai','demo','other','search_restaurants','get_menu','add_to_cart','view_cart','preview_order','place_order','track_order','cancel_order'},
          'twiggy.outcome':{'success','rejected','failure','timeout','interrupted'}}
_HTTP={'twiggy.method':{'GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD','OTHER'},
       'twiggy.category':{'mcp','health','evaluation_token','group','chat','genie','api','other'},
       'twiggy.status_family':{'1xx','2xx','3xx','4xx','5xx','unknown'},
       'twiggy.outcome':{'completed','interrupted'}}
_LIFECYCLE={'twiggy.lifecycle':{'order_outbox','cart_reconciliation','other'},
            'twiggy.outcome':{'idle','success','retry','intervention','unknown','committed','not_committed'}}
_METRICS={'twiggy.runtime.calls':_RUNTIME,'twiggy.runtime.duration':_RUNTIME,
          'twiggy.http.requests':_HTTP,'twiggy.http.duration':_HTTP,
          'twiggy.lifecycle.runs':_LIFECYCLE,'twiggy.lifecycle.duration':_LIFECYCLE}


def _attributes(values,allowed):
    return {key:value for key,options in allowed.items()
            if isinstance((value:=values.get(key)),str) and value in options}


def configure():
    """Configure the SDK's local file exporters after explicit local opt-in."""
    directory=os.environ.get('TWIGGY_OTEL_EXPORT_DIRECTORY')
    if not directory:return None
    if os.environ.get('TWIGGY_OTEL_ENABLED')!='1':
        raise RuntimeError('Local telemetry export requires TWIGGY_OTEL_ENABLED=1.')
    raw_interval=os.environ.get('TWIGGY_OTEL_METRIC_INTERVAL_SECONDS','60')
    if not raw_interval.isascii() or not raw_interval.isdecimal() or not 1<=int(raw_interval)<=300:
        raise RuntimeError('Local telemetry interval must be 1 to 300 seconds.')
    try:
        if (metadata.version('opentelemetry-api')!='1.46.2' or
            metadata.version('opentelemetry-sdk')!='1.46.2' or
            metadata.version('opentelemetry-semantic-conventions')!='0.67b2'):
            raise RuntimeError('Optional OpenTelemetry dependencies do not match the reviewed versions.')
        from opentelemetry import metrics,trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor,SpanExporter,SpanExportResult
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import MetricExporter,MetricExportResult,PeriodicExportingMetricReader
        from opentelemetry.sdk.metrics.view import View,DropAggregation
    except (ImportError,metadata.PackageNotFoundError):raise RuntimeError('Optional OpenTelemetry SDK is unavailable.') from None
    if type(trace.get_tracer_provider()).__name__!='ProxyTracerProvider' or type(metrics.get_meter_provider()).__name__!='_ProxyMeterProvider':
        raise RuntimeError('A telemetry provider is already configured.')
    try:fd,_=order_evidence_export._directory(directory)
    except (OSError,order_evidence_export.EvidenceError):raise RuntimeError('Local telemetry directory is unavailable.') from None
    handles=[];names=[]
    try:
        for kind in ('traces','metrics'):
            name='twiggy-'+kind+'-'+str(os.getpid())+'-'+secrets.token_hex(8)+'.jsonl'
            handle=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
            handles.append(handle);names.append(name)
        os.fsync(fd)
    except BaseException:
        for handle in handles:os.close(handle)
        for name in names:
            try:os.unlink(name,dir_fd=fd)
            except OSError:pass
        raise
    finally:os.close(fd)
    trace_stream=os.fdopen(handles[0],'w',encoding='utf-8')
    metric_stream=os.fdopen(handles[1],'w',encoding='utf-8')

    class LocalSpanExporter(SpanExporter):
        def __init__(self):self.lock=threading.Lock();self.closed=False
        def export(self,spans):
            try:
                with self.lock:
                    if self.closed:return SpanExportResult.FAILURE
                    for span in spans:
                        allowed=_SPANS.get(span.name)
                        if allowed is None:continue
                        attrs=_attributes(span.attributes,allowed)
                        context=span.get_span_context();parent=span.parent
                        row={'name':span.name,'trace_id':format(context.trace_id,'032x'),
                             'span_id':format(context.span_id,'016x'),
                             'parent_span_id':format(parent.span_id,'016x') if parent else None,
                             'duration_ms':max(0,(span.end_time-span.start_time)//1_000_000),
                             'attributes':attrs}
                        trace_stream.write(json.dumps(row,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n')
                    trace_stream.flush()
                return SpanExportResult.SUCCESS
            except Exception:return SpanExportResult.FAILURE
        def shutdown(self):
            with self.lock:
                if not self.closed:self.closed=True;trace_stream.close()
        def force_flush(self,timeout_millis=30000):
            try:
                with self.lock:
                    if self.closed:return False
                    trace_stream.flush();os.fsync(trace_stream.fileno())
                return True
            except OSError:return False

    class LocalMetricExporter(MetricExporter):
        def __init__(self):
            super().__init__();self.lock=threading.Lock();self.closed=False
        def export(self,metrics_data,timeout_millis=10000,**kwargs):
            try:
                with self.lock:
                    if self.closed:return MetricExportResult.FAILURE
                    for resource in metrics_data.resource_metrics:
                        for scope in resource.scope_metrics:
                            if scope.scope.name not in ('twiggy.runtime','twiggy.http','twiggy.lifecycle'):continue
                            for metric in scope.metrics:
                                allowed=_METRICS.get(metric.name)
                                if allowed is None:continue
                                for point in metric.data.data_points:
                                    attrs=_attributes(point.attributes,allowed)
                                    if set(attrs)!=set(allowed):continue
                                    row={'name':metric.name,'attributes':attrs}
                                    if hasattr(point,'value'):
                                        value=point.value
                                        if type(value) not in (int,float) or not math.isfinite(value):continue
                                        row.update({'kind':'counter','value':value})
                                    elif hasattr(point,'count') and hasattr(point,'sum'):
                                        if type(point.count) is not int or type(point.sum) not in (int,float) or not math.isfinite(point.sum):continue
                                        row.update({'kind':'histogram','count':point.count,'sum':point.sum})
                                    else:continue
                                    metric_stream.write(json.dumps(row,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n')
                    metric_stream.flush()
                return MetricExportResult.SUCCESS
            except Exception:return MetricExportResult.FAILURE
        def shutdown(self,timeout_millis=30000,**kwargs):
            with self.lock:
                if not self.closed:self.closed=True;metric_stream.close()
        def force_flush(self,timeout_millis=10000):
            try:
                with self.lock:
                    if self.closed:return False
                    metric_stream.flush();os.fsync(metric_stream.fileno())
                return True
            except OSError:return False

    resource=Resource({'service.name':'twiggy-genie'})
    span_exporter=LocalSpanExporter();metric_exporter=LocalMetricExporter()
    tracer=TracerProvider(resource=resource,shutdown_on_exit=False)
    tracer.add_span_processor(SimpleSpanProcessor(span_exporter))
    reader=PeriodicExportingMetricReader(metric_exporter,export_interval_millis=int(raw_interval)*1000)
    views=[View(instrument_name='*',aggregation=DropAggregation()),
           View(meter_name='twiggy.runtime',instrument_name='twiggy.runtime.*',attribute_keys=set(_RUNTIME),aggregation_cardinality_limit=256),
           View(meter_name='twiggy.http',instrument_name='twiggy.http.*',attribute_keys=set(_HTTP),aggregation_cardinality_limit=512),
           View(meter_name='twiggy.lifecycle',instrument_name='twiggy.lifecycle.*',attribute_keys=set(_LIFECYCLE),aggregation_cardinality_limit=32)]
    meter=MeterProvider(resource=resource,metric_readers=[reader],views=views,shutdown_on_exit=False)
    trace.set_tracer_provider(tracer);metrics.set_meter_provider(meter)
    if trace.get_tracer_provider() is not tracer or metrics.get_meter_provider() is not meter:
        meter.shutdown();tracer.shutdown();raise RuntimeError('A telemetry provider is already configured.')
    class Providers:
        def shutdown(self):
            try:meter.shutdown(timeout_millis=5000)
            finally:tracer.shutdown()
    return Providers()
