"""Bounded, privacy-safe process-local HTTP measurements.

This is not distributed tracing or a durable metrics backend.  No request
path, query, headers, identity, payload, or exception text is retained.
Operators may collect a snapshot from the process; no public endpoint is added.
"""
from collections import defaultdict
from contextvars import ContextVar
import logging
import json
import os
import threading
import time

_LOG = logging.getLogger('twiggy.http')
_METHODS = frozenset(('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'HEAD'))
_LIMITS_MS = (10, 50, 100, 250, 500, 1000, 5000, 30000)
_lock = threading.Lock()
_counts = defaultdict(int)
_durations = defaultdict(int)
EVALUATION_MCP_COUNT = ContextVar('evaluation_mcp_count',default=None)


def _category(path):
    if path == '/mcp' or path.startswith('/mcp/'):
        return 'mcp'
    if path == '/health' or path == '/ready':
        return 'health'
    if path == '/api/eval/token':
        return 'evaluation_token'
    if path == '/api/genie/groups' or path.startswith('/api/genie/groups/'):
        return 'group'
    if path == '/api/genie/chat' or path.startswith('/api/genie/chat/'):
        return 'chat'
    if path.startswith('/api/genie/'):
        return 'genie'
    if path.startswith('/api/'):
        return 'api'
    return 'other'


def _record(method, category, status, elapsed_ms, completed):
    method = method if method in _METHODS else 'OTHER'
    family = f'{status // 100}xx' if type(status) is int and 100 <= status <= 599 else 'unknown'
    bucket = next((str(limit) for limit in _LIMITS_MS if elapsed_ms <= limit), 'overflow')
    outcome = 'completed' if completed else 'interrupted'
    with _lock:
        _counts[(method, category, family, outcome)] += 1
        _durations[(category, bucket)] += 1
    try:
        from backend import runtime_observability
        runtime_observability.observe_http(method,category,family,outcome,elapsed_ms)
    except Exception:pass
    # Only fixed enums and an integer duration reach logs; no caller data.
    if os.environ.get('TWIGGY_HTTP_TELEMETRY_LOG') == '1':
        _LOG.info(json.dumps({'event':'http_request','method':method,'category':category,
                              'status_family':family,'outcome':outcome,'duration_ms':int(elapsed_ms)}, separators=(',',':')))


def snapshot():
    """Return a copy of current process aggregates; counts reset on restart."""
    with _lock:
        return {'requests':[{'method':m,'category':c,'status_family':s,'outcome':o,'count':n}
                            for (m,c,s,o),n in sorted(_counts.items())],
                'duration_buckets_ms':[{'category':c,'le':b,'count':n}
                                       for (c,b),n in sorted(_durations.items())]}


class HTTPMetrics:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        start = time.monotonic_ns()
        status = None
        completed = False
        category=_category(scope.get('path',''))
        # The local evaluator enables this for request/response actions.
        # Streaming chat already reports a count in its terminal event.
        count=[0] if category=='genie' and os.environ.get('TWIGGY_EVALUATION_MCP_COUNT')=='1' else None
        marker=EVALUATION_MCP_COUNT.set(count)
        async def measured_send(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message.get('status')
                if count is not None:
                    message={**message,'headers':[*message.get('headers',[]),
                                                  (b'x-twiggy-evaluation-mcp-calls',str(count[0]).encode('ascii'))]}
            await send(message)
        try:
            from backend import runtime_observability
            with runtime_observability.http_span(scope.get('method'),category):
                await self.app(scope, receive, measured_send)
            completed = True
        finally:
            EVALUATION_MCP_COUNT.reset(marker)
            try:
                _record(scope.get('method'), _category(scope.get('path', '')), status,
                        max(0, (time.monotonic_ns() - start) // 1_000_000), completed)
            except Exception:
                # Telemetry must never change an application's outcome.
                pass
