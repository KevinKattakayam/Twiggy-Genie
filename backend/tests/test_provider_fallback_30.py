"""Opt-in fallback exercised through the actual Genie Groq conversation loop."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from backend import genie, provider_resilience


class FallbackTest(unittest.IsolatedAsyncioTestCase):
    async def run_turn(self,responses):
        seen=[];queue=iter(responses)
        def handler(request):
            seen.append((str(request.url),json.loads(request.content)))
            return next(queue)
        transport=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        env={'GROQ_API_KEY':'synthetic','GROQ_MODEL':'primary',
             'OPENAI_API_KEY':'synthetic','OPENAI_MODEL':'secondary','TWIGGY_GROQ_FALLBACK_PROVIDER':'openai'}
        with patch.dict('os.environ',env),patch.object(genie.httpx,'AsyncClient',return_value=transport), \
             patch.object(provider_resilience,'REGISTRY',provider_resilience.CircuitRegistry()):
            events=[x async for x in genie.groq_turn('hello',{'history':[]},mcp)]
        return events,seen

    async def test_explicit_pre_tool_fallback_uses_openai_protocol(self):
        events,seen=await self.run_turn([httpx.Response(429),httpx.Response(200,json={'status':'completed',
            'output':[{'type':'message','content':[{'type':'output_text','text':'Synthetic answer'}]}],
            'usage':{'input_tokens':2,'output_tokens':3}})])
        self.assertEqual(len(seen),2);self.assertIn('groq.com',seen[0][0]);self.assertIn('openai.com',seen[1][0])
        self.assertEqual(seen[1][1]['model'],'secondary');self.assertFalse(seen[1][1]['store'])
        self.assertEqual(events,[('text',{'text':'Synthetic answer'})])

    async def test_malformed_fallback_cannot_execute_tool(self):
        events,seen=await self.run_turn([httpx.Response(503),httpx.Response(200,json={'status':'completed',
            'output':[{'type':'function_call','call_id':'x','name':'view_cart'}]})])
        self.assertEqual(len(seen),2);self.assertEqual(events[0][0],'error')
        self.assertIn('invalid response',events[0][1]['message'])

    async def test_token_guard_does_not_fallback_after_unknown_usage_failure(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,observed_token_limit=100)
        marker=workflow_context.CURRENT.set(ctx)
        try:
            events,seen=await self.run_turn([httpx.Response(429),httpx.Response(200,json={'status':'completed','output':[]})])
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(len(seen),1)
        self.assertIn('groq.com',seen[0][0])
        self.assertEqual(events[-1][0],'error')

    async def test_estimated_budget_does_not_fallback_after_unreported_failure(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,estimated_token_limit=100000,reserved_output_tokens=32)
        marker=workflow_context.CURRENT.set(ctx)
        try:
            events,seen=await self.run_turn([httpx.Response(429),httpx.Response(200,json={'status':'completed','output':[]})])
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(len(seen),1)
        self.assertEqual(events[-1][0],'error')

    async def test_provider_failure_after_successful_cart_write_never_switches_provider(self):
        from backend.tests.test_groq import GroqTest,reply,tool_call
        helper=GroqTest('test_provider_timeout_after_confirmed_write_does_not_repeat_mutation')
        tool=AsyncMock(side_effect=[{'status':'OK','data':{'cart_version':1,'constraints':{
            'budget_source':'profile_default','request_allergens':[],'max_eta_minutes':None}}},
            {'status':'OK','data':{}}])
        env={'TWIGGY_GROQ_FALLBACK_PROVIDER':'openai','OPENAI_API_KEY':'synthetic','OPENAI_MODEL':'secondary'}
        with patch.dict('os.environ',env),patch.object(provider_resilience,'REGISTRY',provider_resilience.CircuitRegistry()):
            events,requests,_=await helper.run_turn([reply(tool_call('add_to_cart','{"dish_id":"dal"}','one')),
                                                    httpx.Response(429)],call=tool)
        self.assertEqual(len(requests),2)
        self.assertEqual([x.args[1] for x in tool.await_args_list],['view_cart','add_to_cart'])
        self.assertIn('An earlier cart update succeeded',events[-1][1]['message'])
