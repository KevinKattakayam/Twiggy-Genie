"""Disposable local deployment: persistence and backup over the real MCP transport."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from tools.sqlite_backup import backup

ROOT = Path(__file__).resolve().parents[2]


class DeploymentRestartTest(unittest.TestCase):
    def test_cart_and_order_survive_restart_and_backup_restores_owner_access(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database, restored = root / 'active.sqlite3', root / 'backup.sqlite3'
            subprocess.run([sys.executable, '-m', 'tools.import_catalog', '--format', 'json',
                '--mapping', 'data/fixtures/independent_catalog/mapping.json',
                '--restaurants', 'data/fixtures/independent_catalog/restaurants.json',
                '--dishes', 'data/fixtures/independent_catalog/dishes.json',
                '--source', 'independent-synthetic-v1', '--availability', 'strict',
                '--database', str(database), '--audit', str(root / 'audit.json')],
                cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
            base = f'http://127.0.0.1:{port}'
            server = None

            def start(path):
                env = {**os.environ, 'TWIGGY_DEV_DB': str(path),
                       'TWIGGY_CATALOG_SOURCE': 'independent-synthetic-v1',
                       'NO_PROXY': '127.0.0.1,localhost', 'no_proxy': '127.0.0.1,localhost'}
                process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:app',
                    '--host', '127.0.0.1', '--port', str(port), '--no-access-log'],
                    cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for _ in range(150):
                    if process.poll() is not None:
                        self.fail('Deployment process exited before readiness')
                    try:
                        if httpx.get(base + '/ready', timeout=.3, trust_env=False).status_code == 200:
                            return process
                    except httpx.HTTPError:
                        pass
                    time.sleep(.05)
                process.terminate(); process.wait(timeout=10)
                self.fail('Deployment process did not become ready')

            def stop(process):
                if process is not None and process.poll() is None:
                    process.terminate()
                    try: process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill(); process.wait(timeout=10)

            @asynccontextmanager
            async def client(token):
                async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}, trust_env=False) as http:
                    async with streamable_http_client(base+'/mcp', http_client=http) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            yield session

            async def call(session, name, args):
                response = await session.call_tool(name, args)
                self.assertFalse(response.isError)
                self.assertEqual(response.structuredContent['status'], 'OK')
                return response.structuredContent['data']

            async def add(token):
                async with client(token) as session:
                    restaurants = (await call(session, 'search_restaurants', {}))['restaurants']
                    dish = next(d for restaurant in restaurants for d in restaurant['matching_dishes'])
                    await call(session, 'add_to_cart', {'dish_id': dish['id']})
                    return dish['id']

            async def place(token, dish):
                async with client(token) as session:
                    self.assertEqual((await call(session, 'view_cart', {}))['items'][0]['dish_id'], dish)
                    review = await call(session, 'preview_order', {})
                    placed = await call(session, 'place_order', {'confirmation_id':review['confirmation_id']})
                    return placed['order_id'], review['confirmation_id']

            async def verify_restore(token, order, confirmation):
                async with client(token) as session:
                    retry = await call(session, 'place_order', {'confirmation_id':confirmation})
                    self.assertTrue(retry['retry'])
                    self.assertEqual(retry['order_id'], order)
                    self.assertEqual((await call(session, 'track_order', {'order_id':order}))['order_id'], order)
                    self.assertEqual((await call(session, 'cancel_order', {'order_id':order}))['state'], 'CANCELLED')

            async def verify_isolation(stranger, order):
                async with client(stranger) as session:
                    response = await session.call_tool('track_order', {'order_id':order})
                    self.assertFalse(response.isError)
                    self.assertIn(response.structuredContent['status'], ('NOT_FOUND', 'REJECTED'))

            async def verify_original(token, order):
                async with client(token) as session:
                    self.assertNotEqual((await call(session, 'track_order', {'order_id':order}))['state'], 'CANCELLED')

            try:
                server = start(database)
                response = httpx.post(base+'/api/eval/token', json={'diet':'veg','allergens':[],
                    'city':'Mysuru','budget':1000}, timeout=5, trust_env=False)
                self.assertEqual(response.status_code, 201)
                token = response.json()['token']
                second = httpx.post(base+'/api/eval/token', json={'diet':'veg','allergens':[],
                    'city':'Mysuru','budget':1000}, timeout=5, trust_env=False)
                self.assertEqual(second.status_code, 201)
                stranger = second.json()['token']
                dish = asyncio.run(add(token))
                stop(server); server = start(database)
                order, confirmation = asyncio.run(place(token, dish))
                backup(database, restored)
                stop(server); server = start(restored)
                asyncio.run(verify_isolation(stranger, order))
                asyncio.run(verify_restore(token, order, confirmation))
                stop(server); server = start(database)
                asyncio.run(verify_original(token, order))
            finally:
                stop(server)
