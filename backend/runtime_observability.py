"""Bounded process-local measurements for admitted provider and MCP calls.

This does not provide distributed tracing, billing data or durable metrics.
No request content, provider response, identity or arbitrary label is kept.
"""
from collections import defaultdict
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
