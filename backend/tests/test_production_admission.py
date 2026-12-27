"""Production admission remains bounded and preserves independent client limits."""
import unittest
import httpx
from backend.app import ProductionAdmission


class AdmissionTest(unittest.IsolatedAsyncioTestCase):
    async def test_limits_and_independent_clients(self):
        async def endpoint(scope, receive, send):
            await send({'type':'http.response.start','status':201,'headers':[]})
            await send({'type':'http.response.body','body':b'{}'})

        app = ProductionAdmission(endpoint)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('192.0.2.1',1234)), base_url='http://local') as first:
            for _ in range(60):
                self.assertEqual((await first.post('/api/eval/token')).status_code,201)
            limited = await first.post('/api/eval/token')
            self.assertEqual(limited.status_code,429)
            self.assertGreater(int(limited.headers['retry-after']),0)
            self.assertEqual((await first.get('/ready')).status_code,201)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('192.0.2.2',1234)), base_url='http://local') as second:
            self.assertEqual((await second.post('/api/eval/token')).status_code,201)
