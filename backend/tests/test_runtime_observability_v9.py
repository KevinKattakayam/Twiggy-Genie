"""Verify measurements follow real call paths without recording caller data."""
import asyncio
import json
import logging
import unittest
from unittest.mock import patch
from backend import genie, provider_orchestration as orchestration, runtime_observability as telemetry


class _Result:
    isError=False
    structuredContent={'status':'OK','data':{'private':'synthetic-private-response'}}


class RuntimeObservabilityTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with telemetry._lock:
            telemetry._counts.clear();telemetry._durations.clear()

    async def test_provider_success_failure_timeout_and_privacy(self):
        async def okay():return 'synthetic-private-response'
        async def fails():raise RuntimeError('synthetic-private-exception')
        async def slow():await asyncio.sleep(.05)
        def adapter(name,fn):return orchestration.Adapter(name,'synthetic-private-model',frozenset({'tools'}),fn)
        with patch.dict('os.environ',{'TWIGGY_RUNTIME_TELEMETRY_LOG':'1'}), self.assertLogs('twiggy.runtime',level=logging.INFO) as logs:
            self.assertEqual((await orchestration.choose([adapter('groq',okay)],frozenset({'tools'}),orchestration.ExecutionState.READ_ONLY,orchestration.Budget.start()))[2],'synthetic-private-response')
            with self.assertRaises(RuntimeError):
                await orchestration.choose([adapter('private-provider-name',fails)],frozenset({'tools'}),orchestration.ExecutionState.READ_ONLY,orchestration.Budget.start())
            with self.assertRaises(asyncio.TimeoutError):
                await orchestration.choose([adapter('openai',slow)],frozenset({'tools'}),orchestration.ExecutionState.READ_ONLY,orchestration.Budget.start(per_attempt_seconds=.001))
        rows=telemetry.snapshot()['calls']
        self.assertEqual({(r['name'],r['outcome']) for r in rows},{('groq','success'),('other','failure'),('openai','timeout')})
        rendered=' '.join(logs.output)+json.dumps(telemetry.snapshot())
        for value in ('synthetic-private-response','synthetic-private-model','synthetic-private-exception','private-provider-name'):
            self.assertNotIn(value,rendered)

    async def test_genie_mcp_transport_instrumented_without_arguments(self):
        class Session:
            async def call_tool(self,name,args):return _Result()
        with patch.dict('os.environ',{'TWIGGY_RUNTIME_TELEMETRY_LOG':'1'}), self.assertLogs('twiggy.runtime',level=logging.INFO) as logs:
            self.assertEqual((await genie.call(Session(),'search_restaurants',{'query':'synthetic-secret-prompt'}))['status'],'OK')
        self.assertEqual(telemetry.snapshot()['calls'],[{'kind':'tool','name':'search_restaurants','outcome':'success','count':1}])
        self.assertNotIn('synthetic-secret-prompt',' '.join(logs.output)+json.dumps(telemetry.snapshot()))

    async def test_tool_failure_remains_failure_and_interruptions_are_distinct(self):
        class Failing:
            async def call_tool(self,name,args):raise RuntimeError('synthetic-private-error')
        with self.assertRaises(RuntimeError):await genie.call(Failing(),'unknown-synthetic-tool',{})
        self.assertEqual(telemetry.snapshot()['calls'],[{'kind':'tool','name':'other','outcome':'failure','count':1}])
        self.assertNotIn('synthetic-private-error',json.dumps(telemetry.snapshot()))
