"""Application and ASGI tests for bounded, privacy-safe HTTP observations."""
import json
import logging
import unittest
from unittest.mock import patch
import httpx
from backend import http_observability as obs
from backend.app import app


class HTTPObservabilityTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with obs._lock:
            obs._counts.clear()
            obs._durations.clear()

    async def test_real_app_health_and_private_url_are_bounded(self):
        with patch.dict('os.environ', {'TWIGGY_HTTP_TELEMETRY_LOG':'1'}), self.assertLogs('twiggy.http', level=logging.INFO) as logs:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                self.assertEqual((await client.get('/health')).status_code,200)
                await client.get('/api/genie/groups/private-invitation-token?secret=private-query',
                                 headers={'Authorization':'Bearer private-bearer'})
        text=' '.join(logs.output)+json.dumps(obs.snapshot())
        for secret in ('private-invitation-token','private-query','private-bearer'):
            self.assertNotIn(secret,text)
        groups=[x for x in obs.snapshot()['requests'] if x['category']=='group']
        self.assertEqual(len(groups),1)
        self.assertEqual(groups[0]['outcome'],'completed')
        self.assertTrue(any(x['category']=='health' for x in obs.snapshot()['requests']))

    async def test_interrupted_stream_is_not_reported_completed(self):
        async def interrupted(scope,receive,send):
            await send({'type':'http.response.start','status':200,'headers':[]})
            raise RuntimeError('private exception')
        async def receive():return {'type':'http.request'}
        async def send(message):pass
        with self.assertRaises(RuntimeError):
            await obs.HTTPMetrics(interrupted)({'type':'http','path':'/mcp','method':'POST'},receive,send)
        row=obs.snapshot()['requests'][0]
        self.assertEqual((row['category'],row['status_family'],row['outcome']),('mcp','2xx','interrupted'))
        self.assertNotIn('private exception',json.dumps(obs.snapshot()))

    async def test_attacker_controlled_methods_and_paths_do_not_create_labels(self):
        async def okay(scope,receive,send):
            await send({'type':'http.response.start','status':204,'headers':[]})
        async def receive():return {'type':'http.request'}
        async def send(message):pass
        middleware=obs.HTTPMetrics(okay)
        for n in range(100):
            await middleware({'type':'http','path':f'/random/private-{n}','method':f'custom-{n}'},receive,send)
        rows=obs.snapshot()['requests']
        self.assertEqual(rows,[{'method':'OTHER','category':'other','status_family':'2xx','outcome':'completed','count':100}])
