"""Bounded measurements for admitted provider and MCP calls.

Process-local aggregates reset on restart. Optional OpenTelemetry API metrics
and active-span events require a separately configured SDK and exporter. No
request content, provider response, identity or arbitrary label is retained.
"""
from collections import defaultdict
from contextlib import contextmanager
import json
import logging
import os
import threading

_providers=frozenset(('groq','openai','demo'))
_tools=frozenset(('search_restaurants','get_menu','add_to_cart','view_cart',
                  'preview_order','place_order','track_order','cancel_order'))
_outcomes=frozenset(('success','rejected','failure','timeout','interrupted'))
_limits=(10,50,100,250,500,1000,5000,30000)
_lock=threading.Lock()
_counts=defaultdict(int)
_durations=defaultdict(int)
_logger=logging.getLogger('twiggy.runtime')
_otel_lock=threading.Lock()
_otel_instruments=None
_otel_http_instruments=None
_otel_lifecycle_instruments=None
_lifecycle_names=frozenset(('order_outbox','cart_reconciliation'))
_lifecycle_outcomes=frozenset(('idle','success','retry','intervention','unknown','committed','not_committed'))


@contextmanager
def _span(name,attributes):
    scope=None
    try:
        if os.environ.get('TWIGGY_OTEL_ENABLED')=='1':
            from opentelemetry import trace
            scope=trace.get_tracer('twiggy.runtime').start_as_current_span(name,
                attributes=attributes,record_exception=False,set_status_on_exception=False)
            scope.__enter__()
    except Exception:
        scope=None
    try:
        yield
    finally:
        if scope is not None:
            try:scope.__exit__(None,None,None)
            except Exception:pass


def provider_span(provider):
    """Start a safe provider span when an operator has enabled the OTel API."""
    name=provider if isinstance(provider,str) and provider in _providers else 'other'
    return _span('twiggy.provider.call',{'twiggy.provider':name})


def tool_span(tool):
    name=tool if isinstance(tool,str) and tool in _tools else 'other'
    return _span('twiggy.mcp.call',{'twiggy.tool':name})


def http_span(method,category):
    methods={'GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD'}
    categories={'mcp','health','evaluation_token','group','chat','genie','api','other'}
    return _span('twiggy.http.request',{'twiggy.method':method if method in methods else 'OTHER',
                                       'twiggy.category':category if category in categories else 'other'})


def lifecycle_span(name):
    name=name if isinstance(name,str) and name in _lifecycle_names else 'other'
    return _span('twiggy.lifecycle.run',{'twiggy.lifecycle':name})


def _otel_observe(kind,name,outcome,duration_ms):
    """Emit only bounded attributes to an operator-configured OTel provider.

    The application does not install an exporter or configure a destination.
    A host may configure an SDK/exporter separately; the OTel API otherwise
    uses its no-op provider. No request, account or operation data is emitted.
    """
    global _otel_instruments
    if os.environ.get('TWIGGY_OTEL_ENABLED')!='1':return
    from opentelemetry import metrics, trace
    if _otel_instruments is None:
        with _otel_lock:
            if _otel_instruments is None:
                meter=metrics.get_meter('twiggy.runtime')
                _otel_instruments=(meter.create_counter('twiggy.runtime.calls',unit='{call}'),
                                   meter.create_histogram('twiggy.runtime.duration',unit='ms'))
    attrs={'twiggy.kind':kind,'twiggy.name':name,'twiggy.outcome':outcome}
    _otel_instruments[0].add(1,attrs)
    _otel_instruments[1].record(duration_ms,attrs)
    span=trace.get_current_span()
    if span.is_recording():
        span.add_event('twiggy.runtime.call',{**attrs,'twiggy.duration_ms':duration_ms})


def observe_http(method,category,family,outcome,duration_ms):
    """Record only bounded HTTP aggregates through a configured OTel provider."""
    global _otel_http_instruments
    if os.environ.get('TWIGGY_OTEL_ENABLED')!='1':return
    methods={'GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD','OTHER'}
    categories={'mcp','health','evaluation_token','group','chat','genie','api','other'}
    families={'1xx','2xx','3xx','4xx','5xx','unknown'}
    outcomes={'completed','interrupted'}
    attrs={'twiggy.method':method if isinstance(method,str) and method in methods else 'OTHER',
           'twiggy.category':category if isinstance(category,str) and category in categories else 'other',
           'twiggy.status_family':family if isinstance(family,str) and family in families else 'unknown',
           'twiggy.outcome':outcome if isinstance(outcome,str) and outcome in outcomes else 'interrupted'}
    try:
        from opentelemetry import metrics
        if _otel_http_instruments is None:
            with _otel_lock:
                if _otel_http_instruments is None:
                    meter=metrics.get_meter('twiggy.http')
                    _otel_http_instruments=(meter.create_counter('twiggy.http.requests',unit='{request}'),
                                            meter.create_histogram('twiggy.http.duration',unit='ms'))
        _otel_http_instruments[0].add(1,attrs)
        _otel_http_instruments[1].record(max(0,int(duration_ms)),attrs)
    except Exception:
        pass


def observe_lifecycle(name,outcome,duration_ns):
    """Bounded background lifecycle measurements; no operation IDs or payloads."""
    global _otel_lifecycle_instruments
    if os.environ.get('TWIGGY_OTEL_ENABLED')!='1':return
    name=name if isinstance(name,str) and name in _lifecycle_names else 'other'
    outcome=outcome if isinstance(outcome,str) and outcome in _lifecycle_outcomes else 'unknown'
    attrs={'twiggy.lifecycle':name,'twiggy.outcome':outcome}
    try:
        from opentelemetry import metrics
        if _otel_lifecycle_instruments is None:
            with _otel_lock:
                if _otel_lifecycle_instruments is None:
                    meter=metrics.get_meter('twiggy.lifecycle')
                    _otel_lifecycle_instruments=(meter.create_counter('twiggy.lifecycle.runs',unit='{run}'),
                                                 meter.create_histogram('twiggy.lifecycle.duration',unit='ms'))
        _otel_lifecycle_instruments[0].add(1,attrs)
        _otel_lifecycle_instruments[1].record(max(0,duration_ns//1_000_000),attrs)
    except Exception:pass


def observe(kind,name,outcome,duration_ns):
    if kind not in ('provider','tool'):return
    allowed=_providers if kind=='provider' else _tools
    name=name if isinstance(name,str) and name in allowed else 'other'
    outcome=outcome if outcome in _outcomes else 'failure'
    duration_ms=max(0,duration_ns//1_000_000)
    bucket=next((str(n) for n in _limits if duration_ms<=n),'overflow')
    with _lock:
        _counts[(kind,name,outcome)]+=1
        _durations[(kind,name,bucket)]+=1
    try:_otel_observe(kind,name,outcome,duration_ms)
    except Exception:
        # Telemetry must never alter authorization, provider or commerce paths.
        pass
    if os.environ.get('TWIGGY_RUNTIME_TELEMETRY_LOG')=='1':
        _logger.info(json.dumps({'event':'runtime_call','kind':kind,'name':name,
                                 'outcome':outcome,'duration_ms':duration_ms},separators=(',',':')))


def snapshot():
    """Return bounded aggregate copies; process restart resets them."""
    with _lock:
        return {'calls':[{'kind':k,'name':n,'outcome':o,'count':v}
                         for (k,n,o),v in sorted(_counts.items())],
                'duration_buckets_ms':[{'kind':k,'name':n,'le':b,'count':v}
                                       for (k,n,b),v in sorted(_durations.items())]}
