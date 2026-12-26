"""Provider health gating; synthetic failures, never live inference."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from backend import genie, groq, provider_resilience as pr


class CircuitTest(unittest.TestCase):
    def test_open_retry_after_single_probe_and_recovery(self):
        now=[10.0];c=pr.Circuit(threshold=2,cooldown=5,clock=lambda:now[0])
        c.failure(c.acquire(),'timeout');c.failure(c.acquire(),'rate_limit',12)
        self.assertEqual(c.state,'OPEN')
        with self.assertRaises(pr.CircuitOpen):c.acquire()
        now[0]=22;probe=c.acquire();self.assertEqual(c.state,'HALF_OPEN')
        with self.assertRaises(pr.CircuitOpen):c.acquire()
        c.success(probe);self.assertEqual(c.state,'CLOSED')

    def test_permanent_failure_does_not_open_and_old_leases_cannot_close(self):
        c=pr.Circuit(threshold=1,cooldown=1,clock=lambda:0)
        old=c.acquire();c.failure(old,'invalid_request');self.assertEqual(c.state,'CLOSED')
        current=c.acquire();c.failure(current,'connection_failure');c.success(old)
        self.assertEqual(c.state,'OPEN')

    def test_provider_model_health_is_isolated_and_capacity_bounded(self):
        registry=pr.CircuitRegistry(limit=2)
        primary=registry.get('groq','first');other=registry.get('groq','second')
        primary.threshold=1;primary.failure(primary.acquire(),'timeout')
        self.assertEqual(primary.state,'OPEN');self.assertEqual(other.state,'CLOSED')
        with self.assertRaises(pr.CircuitOpen):registry.get('openai','third')

    def test_cancelled_probe_can_be_retried(self):
        now=[0];c=pr.Circuit(threshold=1,cooldown=1,clock=lambda:now[0])
        c.failure(c.acquire(),'timeout');now[0]=1
        c.abandon(c.acquire());self.assertTrue(c.acquire().probe)


class IntegratedGroqTest(unittest.IsolatedAsyncioTestCase):
    async def test_genie_turn_gates_provider_after_failure_and_recovers(self):
        now=[0.0];c=pr.Circuit(threshold=1,cooldown=2,clock=lambda:now[0]);requests=[]
        def handler(request):
            requests.append(request)
            if len(requests)==1:return httpx.Response(429,headers={'retry-after':'4'})
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'Synthetic reply'}}]})
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        async def run():
            http=httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch.object(genie.httpx,'AsyncClient',return_value=http):
                return [x async for x in genie.groq_turn('hello',{'history':[]},mcp)]
        with patch.object(pr,'circuit_for',return_value=c),patch.dict('os.environ',{'GROQ_API_KEY':'synthetic','GROQ_MODEL':'synthetic'}):
            first=await run();second=await run();self.assertIn('rate or quota',first[0][1]['message'])
            self.assertIn('temporarily unavailable',second[0][1]['message']);self.assertEqual(len(requests),1)
            now[0]=4;third=await run();self.assertEqual(len(requests),2)
            self.assertEqual(third[0],('text',{'text':'Synthetic reply'}));self.assertEqual(c.state,'CLOSED')

    async def test_cancelled_request_releases_half_open_probe(self):
        now=[0];c=pr.Circuit(threshold=1,cooldown=1,clock=lambda:now[0]);c.failure(c.acquire(),'timeout');now[0]=1
        with patch.object(pr,'circuit_for',return_value=c),patch.object(groq,'complete',new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):await genie.resilient_groq_complete(None,'key','model',[],[])
        self.assertTrue(c.acquire().probe)
