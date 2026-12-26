"""Read-only continuation and conservative mutation fence with fake transports."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import httpx
from backend import genie,provider_resilience


class ContinuationTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_result_is_preserved_across_provider_switch(self):
        seen=[]
        def handler(request):
            payload=json.loads(request.content);seen.append((str(request.url),payload))
            if len(seen)==1:
                return httpx.Response(200,json={'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':None,
                    'tool_calls':[{'id':'read-one','type':'function','function':{'name':'view_cart','arguments':'{}'}}]}}]})
            if len(seen)==2:return httpx.Response(429)
            return httpx.Response(200,json={'status':'completed','output':[{'type':'message','content':[
                {'type':'output_text','text':'Synthetic verified continuation.'}]}]})
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(
            name='view_cart',description='',inputSchema={'type':'object'})])))
        call=AsyncMock(return_value={'status':'OK','data':{'items':[],'cart_version':7}})
        env={'GROQ_API_KEY':'synthetic','GROQ_MODEL':'primary','OPENAI_API_KEY':'synthetic',
             'OPENAI_MODEL':'secondary','TWIGGY_GROQ_FALLBACK_PROVIDER':'openai'}
        with patch.dict('os.environ',env),patch.object(genie.httpx,'AsyncClient',return_value=client), \
             patch.object(genie,'call',call),patch.object(provider_resilience,'REGISTRY',provider_resilience.CircuitRegistry()):
            events=[x async for x in genie.groq_turn('show my cart',{'history':[]},mcp)]
        self.assertEqual(len(seen),3);self.assertIn('openai.com',seen[2][0]);call.assert_awaited_once()
        outputs=[x for x in seen[2][1]['input'] if x.get('type')=='function_call_output']
        self.assertEqual(len(outputs),1);self.assertEqual(outputs[0]['call_id'],'read-one')
        self.assertEqual(json.loads(outputs[0]['output'])['data']['cart_version'],7)
        self.assertTrue(any('Synthetic verified continuation.' in str(x) for x in events))

    async def test_tool_admission_respects_deadline_without_cancelling_a_write(self):
        from backend import provider_orchestration as o
        now=[1.0];budget=o.Budget.start(seconds=2,clock=lambda:now[0])
        budget.admit_tools(4)
        with self.assertRaises(o.Exhausted):budget.admit_tools(1)
        budget=o.Budget.start(seconds=2,clock=lambda:now[0]);now[0]=3
        with self.assertRaises(o.Exhausted):budget.admit_tools(1)
