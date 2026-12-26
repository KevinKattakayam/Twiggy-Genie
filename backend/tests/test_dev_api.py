import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.dev_api import create_handler, initialize


class DevelopmentAPITest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / 'test.sqlite3')
        initialize(self.db)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), create_handler(self.db))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, path, payload=None, token=None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['Authorization'] = f'Bearer {token}'
        request = Request(self.url + path, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
        try:
            response = urlopen(request)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_fresh_tokens_and_profiles_are_isolated(self):
        payload = {'diet': 'veg', 'allergens': ['groundnut'], 'city': 'Pune', 'budget': 500}
        status, first = self.request('/api/eval/token', payload)
        self.assertEqual(status, 201)
        _, second = self.request('/api/eval/token', {**payload, 'diet': 'jain'})
        self.assertNotEqual(first['token'], second['token'])
        _, profile_a = self.request('/api/profile', token=first['token'])
        _, profile_b = self.request('/api/profile', token=second['token'])
        self.assertNotEqual(profile_a['id'], profile_b['id'])
        self.assertEqual(profile_a['diet'], 'veg')
        self.assertEqual(profile_b['diet'], 'jain')
        with sqlite3.connect(self.db) as db:
            stored = str(db.execute('SELECT token_hash FROM tokens').fetchall())
        self.assertNotIn(first['token'], stored)
        self.assertEqual(self.request('/api/profile', token='forged')[0], 401)
        self.assertEqual(self.request('/api/profile')[0], 401)

    def test_invalid_profiles_do_not_create_users(self):
        good = {'diet': 'veg', 'allergens': [], 'city': 'Pune', 'budget': 500}
        for patch in ({'diet': 'invalid'}, {'allergens': None}, {'city': ' '}, {'budget': True}, {'budget': -1}):
            self.assertEqual(self.request('/api/eval/token', {**good, **patch})[0], 400)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM users').fetchone()[0], 0)

    def test_all_contract_diets(self):
        for diet in ('veg', 'jain', 'eggetarian', 'nonveg'):
            self.assertEqual(self.request('/api/eval/token', {'diet': diet, 'allergens': [], 'city': 'Delhi', 'budget': 0})[0], 201)


if __name__ == '__main__':
    unittest.main()
