"""Explicit local OpenTelemetry SDK trace export with bounded, private fields.

No exporter is enabled by default. The configured destination must be a private
local directory; no URL, request content, credential, model response or exception
text is written. This is not a remote collector or production observability stack.
"""
import json
import os
import secrets
import threading
from importlib import metadata
from backend import order_evidence_export

_ALLOWED={
    'twiggy.http.request':{'twiggy.method':{'GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD','OTHER'},
                           'twiggy.category':{'mcp','health','evaluation_token','group','chat','genie','api','other'}},
    'twiggy.provider.call':{'twiggy.provider':{'groq','openai','demo','other'}},
    'twiggy.mcp.call':{'twiggy.tool':{'search_restaurants','get_menu','add_to_cart','view_cart','preview_order','place_order','track_order','cancel_order','other'}},
}


def configure():
    """Configure one SDK file exporter only after explicit local opt-in."""
    directory=os.environ.get('TWIGGY_OTEL_EXPORT_DIRECTORY')
    if not directory:return None
    if os.environ.get('TWIGGY_OTEL_ENABLED')!='1':
        raise RuntimeError('Local telemetry export requires TWIGGY_OTEL_ENABLED=1.')
    # SDK is optional and only imported when the operator enables this exporter.
    try:
        if (metadata.version('opentelemetry-api')!='1.46.2' or
            metadata.version('opentelemetry-sdk')!='1.46.2' or
            metadata.version('opentelemetry-semantic-conventions')!='0.67b2'):
            raise RuntimeError('Optional OpenTelemetry dependencies do not match the reviewed versions.')
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
    except (ImportError,metadata.PackageNotFoundError):raise RuntimeError('Optional OpenTelemetry SDK is unavailable.') from None
    try:fd,_=order_evidence_export._directory(directory)
    except (OSError,order_evidence_export.EvidenceError):raise RuntimeError('Local telemetry directory is unavailable.') from None
    try:
        name='twiggy-traces-'+str(os.getpid())+'-'+secrets.token_hex(8)+'.jsonl'
        filefd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
        os.fsync(fd)
    finally:os.close(fd)
    stream=os.fdopen(filefd,'w',encoding='utf-8')

    class LocalExporter(SpanExporter):
        def __init__(self):self.lock=threading.Lock();self.closed=False
        def export(self,spans):
            try:
                with self.lock:
                    if self.closed:return SpanExportResult.FAILURE
                    for span in spans:
                        allowed=_ALLOWED.get(span.name)
                        if allowed is None:continue
                        attrs={key:value for key,values in allowed.items()
                               if isinstance((value:=span.attributes.get(key)),str) and value in values}
                        context=span.get_span_context();parent=span.parent
                        row={'name':span.name,'trace_id':format(context.trace_id,'032x'),
                             'span_id':format(context.span_id,'016x'),
                             'parent_span_id':format(parent.span_id,'016x') if parent else None,
                             'duration_ms':max(0,(span.end_time-span.start_time)//1_000_000),
                             'attributes':attrs}
                        stream.write(json.dumps(row,sort_keys=True,separators=(',',':'))+'\n')
                    stream.flush()
                return SpanExportResult.SUCCESS
            except Exception:return SpanExportResult.FAILURE
        def shutdown(self):
            with self.lock:
                if not self.closed:self.closed=True;stream.close()
        def force_flush(self,timeout_millis=30000):
            try:
                with self.lock:
                    if self.closed:return False
                    stream.flush();os.fsync(stream.fileno())
                return True
            except OSError:return False

    exporter=LocalExporter()
    provider=TracerProvider(resource=Resource({'service.name':'twiggy-genie'}),shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    if trace.get_tracer_provider() is not provider:
        provider.shutdown();raise RuntimeError('A telemetry provider is already configured.')
    return provider
