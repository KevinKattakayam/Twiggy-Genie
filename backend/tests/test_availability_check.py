"""Non-mutating monitoring probe; no external network."""
import unittest
import httpx
from tools.availability_check import check, validate_origin


class AvailabilityCheckTest(unittest.IsolatedAsyncioTestCase):
    def test_origin_restrictions(self):
        self.assertEqual(validate_origin('https://stage.example/'), 'https://stage.example')
        self.assertEqual(validate_origin('http://127.0.0.1:8001', True), 'http://127.0.0.1:8001')
        for origin, allow in [('http://example.com', True), ('http://127.0.0.1', False),
                              ('https://user:secret@example.com', False), ('https://example.com/path', False),
                              ('https://example.com/?token=secret', False), ('https://example.com:notaport', False)]:
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                validate_origin(origin, allow)

    async def test_probe_checks_both_statuses_without_mutation_or_redirects(self):
        seen = []
        def handler(request):
            seen.append((request.method, request.url.path))
            return httpx.Response(200, json={'status':'ok' if request.url.path == '/health' else 'ready'})
        self.assertTrue(await check('https://stage.example', transport=httpx.MockTransport(handler)))
        self.assertEqual(seen, [('GET','/health'), ('GET','/ready')])
        self.assertFalse(await check('https://stage.example', transport=httpx.MockTransport(lambda r:httpx.Response(302))))
        self.assertFalse(await check('https://stage.example', transport=httpx.MockTransport(lambda r:httpx.Response(200, text='bad'))))

    async def test_unready_returns_failure(self):
        def handler(request):
            return httpx.Response(200, json={'status':'ok'}) if request.url.path == '/health' else httpx.Response(503)
        self.assertFalse(await check('https://stage.example', transport=httpx.MockTransport(handler)))
