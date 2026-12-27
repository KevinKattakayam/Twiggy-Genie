import unittest
from unittest.mock import AsyncMock, patch

from backend import chat_continuation, genie
from backend.dev_api import connect
from backend.tests.test_targeted_repair_v20 import TargetedRepairTest


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        TargetedRepairTest.setUp(self)

    def tearDown(self):
        TargetedRepairTest.tearDown(self)

    def test_owner_revision_expiry_and_current_state(self):
        history = [{'role':'user', 'content':'No peanuts, please'},
                   {'role':'assistant', 'content':'What would you like?'}]
        self.assertEqual(chat_continuation.save(self.db, 1, 0, history, now=10), 1)
        self.assertEqual(chat_continuation.load(self.db, 1, now=11)['history'], history)
        self.assertEqual(chat_continuation.load(self.db, 2, now=11)['history'], [])
        with self.assertRaises(ValueError):
            chat_continuation.save(self.db, 1, 0, history, now=11)
        with connect(self.db) as db:
            db.execute('UPDATE users SET budget=800 WHERE id=1')
        stale = chat_continuation.load(self.db, 1, now=12)
        self.assertFalse(stale['restored'])
        self.assertEqual(stale['history'], [])
        self.assertEqual(stale['revision'], 1)
        self.assertEqual(chat_continuation.save(self.db, 1, 1, history, now=12), 2)
        self.assertEqual(chat_continuation.load(self.db, 1, now=12 + chat_continuation.TTL)['history'], [])

    def test_reset_and_changed_state_are_revision_bound(self):
        from backend import proposals
        history = [{'role':'user', 'content':'My earlier request'}]
        fingerprint = proposals.clarification_fingerprint(self.db, 1)
        self.assertEqual(chat_continuation.save(self.db, 1, 0, history, expected_fingerprint=fingerprint), 1)
        with connect(self.db) as db:
            db.execute('UPDATE users SET budget=800 WHERE id=1')
        with self.assertRaises(ValueError):
            chat_continuation.save(self.db, 1, 1, history, expected_fingerprint=fingerprint)
        self.assertEqual(chat_continuation.reset(self.db, 1, 1), 2)
        self.assertEqual(chat_continuation.load(self.db, 1)['history'], [])
        with self.assertRaises(ValueError):
            chat_continuation.reset(self.db, 1, 1)

    def test_no_tool_arguments_or_execution_authority_in_saved_context(self):
        with self.assertRaises(ValueError):
            chat_continuation.save(self.db, 1, 0, [{'role':'tool','content':'{}'}])
        with self.assertRaises(ValueError):
            chat_continuation.save(self.db, 1, 0, [{'role':'assistant','content':'ok','approval':'yes'}])


class RestoredSafetyTest(unittest.IsolatedAsyncioTestCase):
    async def test_restored_context_cannot_authorize_model_mutation(self):
        with patch.object(genie, 'call', AsyncMock()) as call:
            for name in ('add_to_cart',):
                result = await genie.model_tool(None, name, '{}', 'Add it', set(), restored_context=True)
                self.assertEqual(result['status'], 'CLARIFY')
            call.assert_not_awaited()

class ContinuationHTTPTest(unittest.TestCase):
    def test_authenticated_restart_and_explicit_reset(self):
        import json
        import os
        import socket
        import subprocess
        import sys
        import tempfile
        import time
        from pathlib import Path
        import httpx

        with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            sock.close()
            base = f'http://127.0.0.1:{port}'
            path = str(Path(directory) / 'app.sqlite3')
            env = {**os.environ, 'TWIGGY_DEV_DB':path, 'TWIGGY_MCP_URL':base + '/mcp',
                   'TWIGGY_PROVIDER':'demo', 'NO_PROXY':'127.0.0.1,localhost'}
            process = None
            def start(client):
                nonlocal process
                process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:app',
                    '--host', '127.0.0.1', '--port', str(port), '--no-access-log'], env=env,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for _ in range(100):
                    if process.poll() is not None:
                        self.fail('Application exited')
                    try:
                        if client.get('/ready', timeout=1).status_code == 200:
                            return
                    except httpx.HTTPError:
                        pass
                    time.sleep(.1)
                self.fail('Application did not start')
            def stop():
                nonlocal process
                if process:
                    process.terminate()
                    try: process.wait(timeout=10)
                    except subprocess.TimeoutExpired: process.kill(); process.wait()
                    process = None
            credentials = {'username':'continuation_customer', 'password':'test-only-password'}
            profile = {'diet':'veg','allergens':[],'city':'Pune','address':'Fixture','budget':1000}
            try:
                with httpx.Client(base_url=base, headers={'X-Twiggy-Request':'1'}, trust_env=False, timeout=30) as client:
                    start(client)
                    self.assertEqual(client.post('/api/genie/signup', json={**credentials,'profile':profile}).status_code, 202)
                    self.assertEqual(client.post('/api/genie/login', json=credentials).status_code, 200)
                    def chat(message):
                        response = client.post('/api/genie/chat', json={'message':message})
                        self.assertEqual(response.status_code, 200)
                        return dict((lines[0][7:], json.loads(lines[1][6:]))
                                    for frame in response.text.strip().split('\n\n')
                                    if (lines := frame.split('\n'))[0].startswith('event: '))

                    search = chat('find veg paneer without soy')['recommendations']
                    first = search['restaurants'][0]['matching_dishes'][0]
                    with connect(path) as db:
                        row = db.execute('SELECT user_id,revision,history FROM chat_continuation_v1').fetchone()
                    self.assertIsNotNone(row)
                    self.assertIn('find veg paneer without soy', row[2])
                    self.assertIn('whole order', chat('Keep it under ₹300')['text']['text'])
                    stop()
                    client.cookies.clear()
                    start(client)
                    self.assertEqual(client.post('/api/genie/login', json=credentials).status_code, 200)
                    review = chat('the total please')['budget_review']
                    self.assertTrue(review['proposals'])
                    state = client.get('/api/genie/state').json()
                    self.assertEqual(state['cart']['constraints']['budget_paise'], 100000)
                    self.assertFalse(state['cart']['items'])
                    resumed = chat('/resume')['recommendations']
                    current = resumed['restaurants'][0]['matching_dishes'][0]
                    self.assertEqual(first['id'], current['id'])
                    self.assertNotEqual(first['recommendation_context'], current['recommendation_context'])
                    self.assertTrue(resumed['read_only'])
                    self.assertIn('Started a fresh conversation', chat('/new')['text']['text'])
                    with connect(path) as db:
                        saved = db.execute('SELECT revision,history FROM chat_continuation_v1 WHERE user_id=?', (row[0],)).fetchone()
                    self.assertGreater(saved[0], row[1])
                    self.assertEqual(saved[1], '[]')
                    added = client.post('/api/genie/cart', json={'dish_id':first['id'],'quantity':1}).json()
                    self.assertEqual(added['result']['status'],'OK')
                    self.assertIn('Which cart item',chat('make it two')['text']['text'])
                    stop()
                    client.cookies.clear()
                    start(client)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    edit = chat(first['name'])['cart_edit_review']['proposals'][0]
                    self.assertEqual(client.get('/api/genie/state').json()['cart']['items'][0]['quantity'],1)
                    applied = client.post('/api/genie/proposals/apply',json={'proposal_id':edit['proposal_id']}).json()
                    self.assertEqual(applied['cart']['items'][0]['quantity'],2)
            finally:
                stop()
