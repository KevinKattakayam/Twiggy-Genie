"""MockTransport provider error classification; no live provider calls."""
import asyncio
from contextlib import asynccontextmanager
import json
import unittest
from unittest.mock import patch
import httpx
from starlette.requests import Request
from backend import diagnostics,genie,groq
from evals.organizer_tasks import parse_events

class ProviderErrorTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_status_and_allowlisted_error_codes(self):
        cases=[(401,'invalid_api_key','authentication_failure'),(403,'permission_denied','permission_failure'),
               (404,'model_not_found','model_unavailable'),(400,'invalid_request_error','invalid_request'),
               (400,'tool_use_failed','tool_call_generation_failure'),(429,'rate_limit_exceeded','rate_limit'),
               (429,'insufficient_quota','quota_or_billing'),(429,None,'rate_limit_or_quota'),
               (500,'server_error','provider_server_failure'),(418,'secret-injected-value','unknown_provider_failure')]
        for status,code,category in cases:
            with self.subTest(status=status,code=code):
                def handler(_): return httpx.Response(status,json={'error':{'code':code,'message':'Bearer gsk-secret 123 Hidden Road'}},headers={'Retry-After':'17'})
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    with patch.object(groq,'authentication_failed',False):
                        with self.assertRaises(groq.GroqError) as caught: await groq.complete(client,'private-key','synthetic-model',[],[])
                error=caught.exception
                self.assertEqual((error.classification,error.http_status,error.retry_after_seconds),(category,status,17))
                self.assertNotIn('gsk-secret',str(error));self.assertNotIn('Hidden',str(error))
                if code=='secret-injected-value': self.assertIsNone(error.code)

    async def test_timeout_connection_and_malformed_are_distinct(self):
        cases=[(httpx.ReadTimeout('secret'),'timeout'),(httpx.ConnectError('secret'),'connection_failure')]
        for failure,category in cases:
            async def handler(_): raise failure
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(groq.GroqError) as caught: await groq.complete(client,'private-key','synthetic-model',[],[])
            self.assertEqual(caught.exception.classification,category)
            self.assertNotIn('secret',str(caught.exception))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'broken':'private'}))) as client:
            with self.assertRaises(groq.GroqError) as caught: await groq.complete(client,'private-key','synthetic-model',[],[])
        self.assertEqual(caught.exception.classification,'malformed_response')

    async def test_local_handler_exception_is_not_a_provider_failure(self):
        @asynccontextmanager
        async def broken_client(_):
            raise RuntimeError('private-local-exception')
            yield
        sid='test-synthetic-session';genie.SESSIONS[sid]={'uid':1,'token':'secret-token','history':[],
            'approval':'NO_PENDING_PREVIEW','pending':None,'lock':asyncio.Lock(),'order_id':None}
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/chat',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        rows=[];marker=diagnostics.COLLECTOR.set(rows)
        try:
            with patch.object(genie,'client',broken_client),patch.object(genie,'require_resolved'),patch.object(genie.proposals,'advance_scope',return_value='scope'):
                response=await genie.chat(genie.Chat(message='Find meals'),request,'1',sid)
                chunks=[x async for x in response.body_iterator]
            events=parse_events(''.join(x.decode() if isinstance(x,bytes) else x for x in chunks))
            self.assertTrue(events.get('error'))
            self.assertTrue(any(row.get('event')=='local_application_failure' for row in rows))
            self.assertFalse(any(row.get('event')=='provider_failure' for row in rows))
            self.assertNotIn('private-local-exception',json.dumps(rows))
        finally:
            diagnostics.COLLECTOR.reset(marker);genie.SESSIONS.pop(sid,None)
