"""Actual HTTP and official SDK client/server integration tests."""
import asyncio
import json
from contextlib import asynccontextmanager
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

NAMES = {'search_restaurants', 'get_menu', 'add_to_cart', 'view_cart', 'preview_order', 'place_order', 'track_order', 'cancel_order'}

class MCPIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.db = str(Path(cls.temp.name) / 'test.sqlite3')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            cls.port = sock.getsockname()[1]
        cls.base = f'http://127.0.0.1:{cls.port}'
        cls.process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:app', '--host', '127.0.0.1', '--port', str(cls.port), '--no-access-log'], env={**os.environ, 'TWIGGY_DEV_DB': cls.db}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if httpx.get(cls.base + '/health', timeout=0.3).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(.05)
        else:
            cls.process.terminate()
            raise RuntimeError('Server failed to start')

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=10)
        cls.temp.cleanup()

    def token(self, diet='veg', allergens=None):
        r = httpx.post(self.base + '/api/eval/token', json={'diet': diet, 'allergens': allergens or [], 'city': 'Pune', 'budget': 500})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.headers.get('Cache-Control'), 'no-store')
        return r.json()['token']

    @asynccontextmanager
    async def client(self, token):
        async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
            async with streamable_http_client(self.base + '/mcp', http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    def test_tokens_and_validation(self):
        for diet in ('veg', 'jain', 'eggetarian', 'nonveg'):
            token = self.token(diet)
            self.assertEqual(httpx.get(self.base + '/api/profile', headers={'Authorization': 'Bearer '+token}).json()['diet'], diet)
        token = self.token()
        with sqlite3.connect(self.db) as db:
            self.assertNotIn(token, str(db.execute('select token_hash from tokens').fetchall()))
        self.assertEqual(httpx.post(self.base + '/api/eval/token', json={'diet':'veg','allergens':[],'city':'Pune','budget':True}).status_code, 422)
        self.assertEqual(httpx.post(self.base + '/mcp').status_code, 401)
        self.assertEqual(httpx.post(self.base + '/mcp', headers={'Authorization':'Bearer forged'}).status_code, 401)
        self.assertEqual(httpx.get(self.base + '/api/profile').status_code, 401)

    def test_independent_whole_and_per_dish_budgets_over_mcp(self):
        async def verify():
            async with self.client(self.token()) as client:
                async def call(name, args):
                    result = await client.call_tool(name, args)
                    self.assertFalse(result.isError)
                    return result.structuredContent
                update = await call('add_to_cart', {'dish_id':'', 'operation':'constraints',
                    'budget_paise':30000, 'per_item_budget_paise':30000, 'expected_cart_version':0})
                self.assertEqual(update['status'], 'OK')
                rejected = await call('add_to_cart', {'dish_id':'d4', 'quantity':2})
                self.assertEqual(rejected['status'], 'REJECTED')
                self.assertEqual((await call('view_cart', {}))['data']['items'], [])
                self.assertEqual((await call('add_to_cart', {'dish_id':'d4'}))['status'], 'OK')
                preview = await call('preview_order', {})
                self.assertEqual(preview['status'], 'OK')
                version = (await call('view_cart', {}))['data']['cart_version']
                update = await call('add_to_cart', {'dish_id':'', 'operation':'constraints',
                    'budget_paise':50000, 'per_item_budget_paise':20000, 'expected_cart_version':version})
                self.assertEqual(update['status'], 'OK')
                self.assertEqual((await call('search_restaurants', {'query':'paneer'}))['data']['restaurants'], [])
                self.assertEqual([dish['id'] for dish in (await call('get_menu', {'restaurant_id':'r1'}))['data']['dishes']], ['d3', 'd4'])
                self.assertEqual((await call('place_order', {'confirmation_id':preview['data']['confirmation_id']}))['status'], 'REJECTED')
                before = (await call('view_cart', {}))['data']
                self.assertEqual((await call('add_to_cart', {'dish_id':'d1', 'operation':'replace',
                    'replace_dish_id':'d4'}))['status'], 'REJECTED')
                self.assertEqual((await call('view_cart', {}))['data'], before)
                self.assertEqual((await call('add_to_cart', {'dish_id':'d4', 'quantity':2,
                    'operation':'set'}))['status'], 'OK')
                current = (await call('view_cart', {}))['data']
                self.assertEqual((current['total_paise'], current['constraints']['budget_paise'],
                    current['constraints']['per_item_budget_paise']), (40000, 50000, 20000))
                self.assertEqual((await call('add_to_cart', {'dish_id':'', 'operation':'constraints',
                    'clear_per_item_budget':True, 'expected_cart_version':version}))['status'], 'REJECTED')
                self.assertEqual((await call('view_cart', {}))['data'], current)
        asyncio.run(verify())

    def test_cart_tool_rejects_coercion_without_changing_state(self):
        async def verify():
            async with self.client(self.token()) as client:
                before = (await client.call_tool('view_cart', {})).structuredContent
                for arguments in (
                    {'dish_id':'d4', 'quantity':True},
                    {'dish_id':'d4', 'quantity':'2'},
                    {'dish_id':'d4', 'expected_cart_version':False},
                    {'dish_id':'', 'operation':'constraints', 'budget_paise':'25000'},
                    {'dish_id':'', 'operation':'constraints', 'reset_constraints':'true'},
                ):
                    with self.subTest(arguments=arguments):
                        self.assertTrue((await client.call_tool('add_to_cart', arguments)).isError)
                self.assertEqual((await client.call_tool('view_cart', {})).structuredContent, before)
        asyncio.run(verify())

    def test_sdk_tools_isolation_and_policy(self):
        first, second = self.token(allergens=['groundnut']), self.token('eggetarian')
        async def run():
            async with self.client(first) as a, self.client(second) as b:
                listing = await a.list_tools()
                self.assertEqual({t.name for t in listing.tools}, NAMES)
                self.assertTrue(all(t.inputSchema and t.outputSchema for t in listing.tools))
                async def call(session, name, args):
                    response = await session.call_tool(name, args)
                    self.assertFalse(response.isError, str(response))
                    return response.structuredContent
                search = await call(a, 'search_restaurants', {})
                ids = {d['id'] for d in search['data']['restaurants'][0]['matching_dishes']}
                self.assertEqual(ids, {'d1', 'd4'})
                menu = await call(a, 'get_menu', {'restaurant_id':'r1'})
                self.assertEqual({d['id'] for d in menu['data']['dishes']}, ids)
                self.assertEqual((await call(a, 'get_menu', {'restaurant_id':'missing'}))['status'], 'NOT_FOUND')
                for dish in ('d2','d3','d5'):
                    self.assertEqual((await call(a, 'add_to_cart', {'dish_id':dish}))['status'], 'REJECTED')
                self.assertEqual((await call(a, 'add_to_cart', {'dish_id':'missing'}))['status'], 'NOT_FOUND')
                self.assertEqual((await call(a, 'add_to_cart', {'dish_id':'d1'}))['status'], 'OK')
                self.assertEqual((await call(b, 'view_cart', {}))['data']['items'], [])
                self.assertEqual((await call(a, 'place_order', {'confirmation_id':'forged'}))['status'], 'REJECTED')
                self.assertEqual((await call(a, 'preview_order', {}))['status'], 'OK')
                async def check(session, expected):
                    for _ in range(10):
                        self.assertEqual(len((await call(session, 'view_cart', {}))['data']['items']), expected)
                await asyncio.gather(check(a, 1), check(b, 0))
        asyncio.run(run())


    def test_revision_revert_rejects_old_checkout_and_allows_fresh(self):
        token = self.token()
        async def run():
            async with self.client(token) as session:
                async def call(name, args):
                    response = await session.call_tool(name, args)
                    self.assertFalse(response.isError)
                    return response.structuredContent
                self.assertEqual((await call('add_to_cart', {'dish_id':'d4'}))['status'], 'OK')
                preview = await call('preview_order', {})
                self.assertEqual(preview['status'], 'OK')
                old_token = preview['data']['confirmation_id']
                with sqlite3.connect(self.db) as db:
                    original = db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                    before = db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                    changed = json.loads(original)
                    next(d for r in changed for d in r['dishes'] if d['id']=='d4')['price_paise'] += 1
                    db.execute('UPDATE development_catalog SET restaurants=?', (json.dumps(changed),))
                    db.execute('UPDATE development_catalog SET restaurants=?', (original,))
                    after = db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                    self.assertEqual(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0], original)
                    self.assertEqual(after, (before[0],before[1]+2))
                stale = await call('place_order', {'confirmation_id':old_token})
                self.assertEqual(stale['status'], 'REJECTED')
                self.assertEqual(len((await call('view_cart', {}))['data']['items']), 1)
                fresh = await call('preview_order', {})
                confirmation = fresh['data']['confirmation_id']
                placed = await call('place_order', {'confirmation_id':confirmation})
                self.assertEqual(placed['status'], 'OK')
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=?', (json.dumps(changed),))
                retry = await call('place_order', {'confirmation_id':confirmation})
                self.assertEqual(retry['status'], 'OK')
                self.assertTrue(retry['data']['retry'])
                with sqlite3.connect(self.db) as db:
                    from hashlib import sha256
                    self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE confirmation_hash=?', (sha256(confirmation.encode()).hexdigest(),)).fetchone()[0], 1)
                    db.execute('UPDATE development_catalog SET restaurants=?', (original,))
        asyncio.run(run())

    def test_full_checkout_over_mcp(self):
        token = self.token()
        async def run():
            async with self.client(token) as session:
                async def call(name, args):
                    result = await session.call_tool(name, args)
                    self.assertFalse(result.isError, str(result))
                    return result.structuredContent
                self.assertEqual((await call('add_to_cart', {'dish_id':'d4'}))['status'], 'OK')
                preview = await call('preview_order', {})
                self.assertEqual(preview['data']['preview']['total_paise'], 20000)
                placed = await call('place_order', {'confirmation_id':preview['data']['confirmation_id']})
                self.assertEqual(placed['status'], 'OK')
                order_id = placed['data']['order_id']
                self.assertEqual((await call('track_order', {'order_id':order_id}))['data']['state'], 'PLACED')
                self.assertTrue((await call('place_order', {'confirmation_id':preview['data']['confirmation_id']}))['data']['retry'])
                self.assertEqual((await call('cancel_order', {'order_id':order_id}))['data']['state'], 'CANCELLED')
        asyncio.run(run())

    def test_order_spice_contract_through_official_mcp_sdk(self):
        token = self.token(allergens=['peanut'])
        with sqlite3.connect(self.db) as db:
            catalog = json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    dish['spice_level'] = {'d1':2,'d2':5,'d3':0,'d4':4,'d5':3}.get(dish['id'], 0)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        async def run():
            async with self.client(token) as session:
                async def call(name,args):
                    result=await session.call_tool(name,args)
                    self.assertFalse(result.isError,str(result))
                    return result.structuredContent
                set_contract=await call('add_to_cart',{'dish_id':'','operation':'restrict','min_spice_level':4,'max_spice_level':5,'expected_cart_version':0})
                self.assertEqual(set_contract['status'],'OK')
                found=await call('search_restaurants',{})
                ids={d['id'] for r in found['data']['restaurants'] for d in r['matching_dishes']}
                self.assertIn('d4',ids); self.assertNotIn('d1',ids); self.assertNotIn('d3',ids)
                self.assertEqual((await call('add_to_cart',{'dish_id':'d1'}))['status'],'REJECTED')
                self.assertEqual((await call('add_to_cart',{'dish_id':'d3'}))['status'],'REJECTED')
                self.assertEqual((await call('add_to_cart',{'dish_id':'d2'}))['status'],'REJECTED')
                self.assertEqual((await call('add_to_cart',{'dish_id':'d4'}))['status'],'OK')
                preview=await call('preview_order',{})
                self.assertEqual(preview['status'],'OK')
                self.assertEqual(preview['data']['preview']['constraints']['min_spice_level'],4)
                placed=await call('place_order',{'confirmation_id':preview['data']['confirmation_id']})
                self.assertEqual(placed['status'],'OK')
                tracked=await call('track_order',{'order_id':placed['data']['order_id']})
                self.assertEqual(tracked['data']['state'],'PLACED')
                with sqlite3.connect(self.db) as db:
                    stored=json.loads(db.execute('SELECT snapshot FROM orders WHERE user_id=(SELECT user_id FROM tokens WHERE token_hash=?)', (__import__('hashlib').sha256(token.encode()).hexdigest(),)).fetchone()[0])
                self.assertEqual(stored['constraints']['min_spice_level'],4)
        asyncio.run(run())


    def test_order_survives_server_restart(self):
        token = self.token()
        async def place():
            async with self.client(token) as session:
                self.assertEqual((await session.call_tool('add_to_cart', {'dish_id':'d4'})).structuredContent['status'],'OK')
                preview = (await session.call_tool('preview_order', {})).structuredContent['data']
                return (await session.call_tool('place_order', {'confirmation_id':preview['confirmation_id']})).structuredContent['data']['order_id']
        order_id = asyncio.run(place())
        cls = type(self)
        cls.process.terminate()
        cls.process.wait(timeout=10)
        cls.process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app:app', '--host', '127.0.0.1', '--port', str(cls.port), '--no-access-log'], env={**os.environ, 'TWIGGY_DEV_DB': cls.db}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if httpx.get(cls.base + '/health', timeout=0.3).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(.05)
        else:
            self.fail('Server did not restart')
        async def check():
            async with self.client(token) as session:
                result = (await session.call_tool('track_order', {'order_id':order_id})).structuredContent
                self.assertEqual(result['status'],'OK')
                self.assertEqual(result['data']['state'],'PLACED')
        asyncio.run(check())

    def test_atomic_swap_and_confirmation_lookup(self):
        first, other = self.token(allergens=['peanut']), self.token()
        async def run():
            async with self.client(first) as a, self.client(other) as b:
                async def call(session, name, args):
                    return (await session.call_tool(name, args)).structuredContent
                self.assertEqual((await call(a,'add_to_cart',{'dish_id':'d1'}))['status'],'OK')
                initial = (await call(a,'view_cart',{}))['data']
                for bad in ('d2','d3','d5'):
                    rejected = await call(a,'add_to_cart',{'dish_id':bad,'operation':'replace','replace_dish_id':'d1'})
                    self.assertEqual(rejected['status'],'REJECTED')
                    self.assertEqual((await call(a,'view_cart',{}))['data'],initial)
                self.assertEqual((await call(b,'add_to_cart',{'dish_id':'d4','operation':'replace','replace_dish_id':'d1'}))['status'],'REJECTED')
                self.assertEqual((await call(a,'add_to_cart',{'dish_id':'d4','operation':'replace','replace_dish_id':'d1'}))['status'],'OK')
                preview=(await call(a,'preview_order',{}))['data']['confirmation_id']
                placed=await call(a,'place_order',{'confirmation_id':preview})
                self.assertEqual((await call(b,'track_order',{'confirmation_id':preview}))['status'],'NOT_FOUND')
                recovered=await call(a,'track_order',{'confirmation_id':preview})
                self.assertEqual(recovered['data']['order_id'],placed['data']['order_id'])
        asyncio.run(run())

    def test_model_quantity_guard_and_clarification_over_mcp(self):
        from backend.genie import model_tool, resolve_pending_quantity
        result = httpx.post(self.base + '/api/eval/token', json={
            'diet':'veg', 'allergens':['peanut'], 'city':'Pune', 'budget':2000,
        })
        self.assertEqual(result.status_code, 201)
        token = result.json()['token']

        async def verify():
            async with self.client(token) as client:
                for dish in ('d1', 'd4'):
                    result = await client.call_tool('add_to_cart', {'dish_id':dish})
                    self.assertEqual(result.structuredContent['status'], 'OK')
                unclear = await model_tool(client, 'add_to_cart',
                    '{"dish_id":"d4","quantity":2}', 'order food for two', set())
                self.assertEqual(unclear['status'], 'CLARIFY')
                unchanged = (await client.call_tool('view_cart', {})).structuredContent['data']
                self.assertEqual({i['dish_id']:i['quantity'] for i in unchanged['items']}, {'d1':1,'d4':1})
                ambiguous = await model_tool(client, 'add_to_cart',
                    '{"dish_id":"d4","operation":"set","quantity":2}', 'make it two', set())
                self.assertEqual(ambiguous['status'], 'CLARIFY')
                reply = await resolve_pending_quantity(client, ambiguous['pending'], 'paneer please')
                self.assertEqual(reply['status'], 'OK')
                cart = (await client.call_tool('view_cart', {})).structuredContent['data']
                self.assertEqual({i['dish_id']:i['quantity'] for i in cart['items']}, {'d1':2,'d4':1})
                wrong = await model_tool(client, 'add_to_cart',
                    '{"dish_id":"d1","operation":"set","quantity":2}', 'add two more paneer', set())
                self.assertEqual(wrong['status'], 'REJECTED')
                correct = await model_tool(client, 'add_to_cart',
                    '{"dish_id":"d1","operation":"add","quantity":2}', 'add two more paneer', set())
                self.assertEqual(correct['status'], 'OK')
                ambiguous = await model_tool(client, 'add_to_cart',
                    '{"dish_id":"d1","operation":"set","quantity":2}', 'make it two', set())
                await client.call_tool('add_to_cart', {'dish_id':'d4','quantity':2,'operation':'set'})
                stale = await resolve_pending_quantity(client, ambiguous['pending'], 'paneer')
                self.assertEqual(stale['status'], 'REJECTED')
                cart = (await client.call_tool('view_cart', {})).structuredContent['data']
                self.assertEqual({i['dish_id']:i['quantity'] for i in cart['items']}, {'d1':4,'d4':2})
        asyncio.run(verify())

    def test_owned_basket_proposal_applies_through_official_mcp_client(self):
        from hashlib import sha256
        from backend import proposals

        owner = self.token(allergens=['peanut'])
        other = self.token()
        with sqlite3.connect(self.db) as db:
            uid = db.execute('SELECT user_id FROM tokens WHERE token_hash=?', (sha256(owner.encode()).hexdigest(),)).fetchone()[0]
        review = proposals.create(self.db, uid, 'basket', [['d1'], ['d4']])
        token = review['proposals'][0]['proposal_id']

        async def verify():
            async with self.client(other) as client:
                result = await client.call_tool('add_to_cart', {'dish_id':'', 'proposal_id':token})
                self.assertEqual(result.structuredContent['status'], 'REJECTED')
            async with self.client(owner) as client:
                contradictory = await client.call_tool('add_to_cart', {
                    'dish_id':'d4', 'operation':'remove', 'proposal_id':token})
                self.assertEqual(contradictory.structuredContent['status'], 'REJECTED')
                self.assertEqual((await client.call_tool('view_cart', {})).structuredContent['data']['items'], [])
                result = await client.call_tool('add_to_cart', {'dish_id':'', 'proposal_id':token})
                self.assertEqual(result.structuredContent['status'], 'OK')
                self.assertEqual([(item['dish_id'], item['quantity']) for item in result.structuredContent['data']['items']],
                                 [('d1',1), ('d4',1)])
                self.assertEqual((await client.call_tool('add_to_cart', {'dish_id':'', 'proposal_id':token})).structuredContent['status'], 'REJECTED')
        asyncio.run(verify())

    def test_saved_order_restrictions_enforced_over_mcp(self):
        async def verify():
            async with self.client(self.token('nonveg')) as client:
                async def call(name, args):
                    response = await client.call_tool(name, args)
                    self.assertFalse(response.isError)
                    return response.structuredContent
                initial = await call('add_to_cart', {'dish_id':'d4'})
                before = await call('preview_order', {})
                restricted = await call('add_to_cart', {'dish_id':'', 'operation':'restrict',
                    'request_diet':'veg', 'request_allergens':['groundnut'],
                    'expected_cart_version':initial['data']['cart_version']})
                self.assertEqual(restricted['status'], 'OK')
                self.assertEqual(restricted['data']['constraints']['request_allergens'], ['peanut'])
                self.assertEqual((await call('place_order', {'confirmation_id':before['data']['confirmation_id']}))['status'], 'REJECTED')
                menu = await call('get_menu', {'restaurant_id':'r1'})
                ids = [item['id'] for item in menu['data']['dishes']]
                self.assertNotIn('d2', ids)
                self.assertNotIn('d3', ids)
                self.assertNotIn('d5', ids)
                self.assertEqual((await call('add_to_cart', {'dish_id':'d2'}))['status'], 'REJECTED')
                self.assertEqual((await call('add_to_cart', {'dish_id':'d5'}))['status'], 'REJECTED')
                self.assertEqual((await call('add_to_cart', {'dish_id':'d4', 'operation':'set', 'quantity':1,
                    'request_allergens':[]}))['data']['constraints']['request_allergens'], ['peanut'])
                version = (await call('view_cart', {}))['data']['cart_version']
                marked = await call('add_to_cart', {'dish_id':'', 'operation':'restrict', 'spice_required':True, 'expected_cart_version':version})
                self.assertTrue(marked['data']['constraints']['spice_required'])
                self.assertEqual((await call('search_restaurants', {}))['data']['restaurants'], [])
                self.assertEqual((await call('preview_order', {}))['status'], 'REJECTED')
                self.assertEqual((await call('add_to_cart', {'dish_id':'', 'operation':'clear_spice', 'clear_spice':True,
                    'expected_cart_version':marked['data']['cart_version']}))['status'], 'OK')
                preview = await call('preview_order', {})
                self.assertEqual(preview['data']['preview']['constraints']['request_diet'], 'veg')
                placed = await call('place_order', {'confirmation_id':preview['data']['confirmation_id']})
                self.assertEqual(placed['status'], 'OK')
                self.assertEqual(placed['data']['snapshot']['constraints']['request_allergens'], ['peanut'])
        asyncio.run(verify())

    def test_genie_model_tool_preserves_request_constraints(self):
        from backend.genie import execute_tool
        token = self.token()
        async def run():
            async with self.client(token) as session:
                first = await session.call_tool('add_to_cart', {'dish_id':'d4','budget_paise':20000,'request_allergens':['milk']})
                self.assertEqual(first.structuredContent['status'],'OK')
                search = await execute_tool(session, 'search_restaurants', {})
                dishes=[d['id'] for r in search['data']['restaurants'] for d in r['matching_dishes']]
                self.assertNotIn('d1', dishes)
                menu = await execute_tool(session, 'get_menu', {'restaurant_id': 'r1'})
                self.assertEqual([dish['id'] for dish in menu['data']['dishes']], ['d4'])
                self.assertIsNone(menu['data']['dishes'][0]['eta_minutes'])
                result=await execute_tool(session, 'add_to_cart', {'dish_id':'d4','operation':'set','quantity':1,'budget_paise':50000,'request_allergens':[]})
                self.assertEqual(result['status'],'OK')
                constraints=result['data']['constraints']
                self.assertEqual(constraints['budget_paise'],20000)
                self.assertEqual(constraints['request_allergens'],['milk'])
                unsafe=await execute_tool(session, 'add_to_cart', {'dish_id':'d1','operation':'replace','replace_dish_id':'d4'})
                self.assertEqual(unsafe['status'],'REJECTED')
        asyncio.run(run())

    def test_search_filters_and_cart_version_precondition(self):
        async def verify():
            async with self.client(self.token()) as client:
                async def call(name, args):
                    response = await client.call_tool(name, args)
                    self.assertFalse(response.isError)
                    return response.structuredContent
                restaurant_match = await call('search_restaurants', {'query':'sample spice kitchen','cuisine':'Indian'})
                self.assertTrue(restaurant_match['data']['restaurants'][0]['matching_dishes'])
                self.assertTrue(all(d['query_match'] == 'restaurant' for d in restaurant_match['data']['restaurants'][0]['matching_dishes']))
                dish_match = await call('search_restaurants', {'query':'paneer','cuisine':'Indian'})
                self.assertEqual([d['query_match'] for d in dish_match['data']['restaurants'][0]['matching_dishes']], ['dish'])
                separate = await call('search_restaurants', {'food_query':'paneer', 'restaurant_query':'spice kitchen'})
                self.assertEqual([d['id'] for d in separate['data']['restaurants'][0]['matching_dishes']], ['d1'])
                for args in ({'food_query':'spice kitchen'}, {'food_query':'paneer','restaurant_query':'not here'}):
                    self.assertEqual((await call('search_restaurants', args))['data']['restaurants'], [])
                self.assertEqual((await call('search_restaurants', {'query':'paneer','cuisine':'Italian'}))['data']['restaurants'], [])
                result = await call('search_restaurants', {'cuisine':'Indian','max_price_paise':20000,'min_rating':4})
                self.assertEqual(len(result['data']['restaurants']),1)
                self.assertTrue(all(d['price_paise'] <= 20000 for d in result['data']['restaurants'][0]['matching_dishes']))
                for args in ({'cuisine':'Italian'},{'min_rating':5},{'max_eta_minutes':60}):
                    self.assertEqual((await call('search_restaurants',args))['data']['restaurants'],[])
                cart = await call('view_cart',{})
                version = cart['data']['cart_version']
                self.assertEqual((await call('add_to_cart',{'dish_id':'d4'}))['status'],'OK')
                stale = await call('add_to_cart',{'dish_id':'d4','expected_cart_version':version})
                self.assertEqual(stale['status'],'REJECTED')
                self.assertEqual((await call('view_cart',{}))['data']['items'][0]['quantity'],1)
        asyncio.run(verify())

    def test_rating_filter_handles_unknown_catalog_rating_over_mcp(self):
        with sqlite3.connect(self.db) as db:
            original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            catalog = json.loads(original)
            restaurant_id = catalog[0]['id']
            catalog[0]['rating'] = None
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
        try:
            async def verify():
                async with self.client(self.token()) as client:
                    unfiltered = await client.call_tool('search_restaurants', {})
                    self.assertFalse(unfiltered.isError)
                    restaurants = unfiltered.structuredContent['data']['restaurants']
                    self.assertIn(restaurant_id, [r['id'] for r in restaurants])
                    self.assertIsNone(next(r['rating'] for r in restaurants if r['id']==restaurant_id))
                    filtered = await client.call_tool('search_restaurants', {'min_rating':4})
                    self.assertFalse(filtered.isError)
                    self.assertEqual(filtered.structuredContent['status'], 'OK')
                    self.assertNotIn(restaurant_id, [r['id'] for r in filtered.structuredContent['data']['restaurants']])
            asyncio.run(verify())
        finally:
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))

    def test_search_filter_schema_rejects_invalid_bounds(self):
        async def verify():
            async with self.client(self.token()) as client:
                listing = await client.list_tools()
                schema = next(tool.inputSchema for tool in listing.tools if tool.name=='search_restaurants')
                self.assertEqual(schema['properties']['min_rating']['anyOf'][0]['maximum'], 5)
                for arguments in ({'min_rating':6}, {'min_rating':-1}, {'min_rating':True},
                                  {'max_price_paise':-1}, {'max_price_paise':True},
                                  {'max_eta_minutes':True}, {'query':'x'*201}):
                    response = await client.call_tool('search_restaurants', arguments)
                    self.assertTrue(response.isError, arguments)
                self.assertFalse((await client.call_tool('search_restaurants', {'min_rating':4})).isError)
        asyncio.run(verify())

    def test_structured_intent_search_and_review_over_real_mcp(self):
        from hashlib import sha256
        from backend import genie, proposals
        token = httpx.post(self.base + '/api/eval/token', json={
            'diet':'veg', 'allergens':['groundnut'], 'city':'Pune', 'budget':150,
        }).json()['token']
        with sqlite3.connect(self.db) as db:
            uid = db.execute('SELECT user_id FROM tokens WHERE token_hash=?', (sha256(token.encode()).hexdigest(),)).fetchone()[0]

        async def verify():
            async with self.client(token) as client:
                trace = {'message':'find paneer at sample spice kitchen'}
                marker = genie.SEARCH_CONTEXT.set(trace)
                try:
                    result = await genie.model_tool(client, 'search_restaurants',
                        json.dumps({'food_query':'paneer', 'restaurant_query':'sample spice kitchen'}),
                        trace['message'], set())
                finally:
                    genie.SEARCH_CONTEXT.reset(marker)
                self.assertEqual(result['data']['restaurants'], [])
                self.assertEqual((trace['intent']['food_query'], trace['intent']['restaurant_query']),
                                 ('paneer', 'sample spice kitchen'))
                proposal = proposals.create(self.db, uid, 'alternatives', intent=trace['intent'])
                self.assertEqual(proposal['status'], 'ALTERNATIVES')
                candidate = proposal['proposals'][0]['review']['candidate']
                self.assertEqual((candidate['dish_id'], candidate['proposed']), ('d1', 24900))
                before = (await client.call_tool('view_cart', {})).structuredContent['data']
                self.assertEqual(before['items'], [])
                applied = await client.call_tool('add_to_cart', {
                    'dish_id':'', 'proposal_id':proposal['proposals'][0]['proposal_id']})
                self.assertEqual(applied.structuredContent['status'], 'OK')
                after = (await client.call_tool('view_cart', {})).structuredContent['data']
                self.assertEqual(after['items'], [])
                self.assertEqual(after['constraints']['budget_paise'], 24900)
                invented = await genie.model_tool(client, 'search_restaurants',
                    json.dumps({'food_query':'dal'}), 'find paneer', set())
                self.assertEqual(invented['status'], 'CLARIFY')
        asyncio.run(verify())
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=?', (uid,)).fetchone()[0], 0)

    def test_fence_is_owner_scoped_and_blocks_late_versioned_edit(self):
        token = self.token(allergens=['peanut'])
        other = self.token(allergens=[])
        async def verify():
            async with self.client(token) as client, self.client(other) as second:
                async def call(target, name, args):
                    result = await target.call_tool(name, args)
                    self.assertFalse(result.isError)
                    return result.structuredContent
                before = (await call(client, 'view_cart', {}))['data']
                checked = await call(client, 'add_to_cart', {'dish_id':'', 'operation':'fence'})
                self.assertEqual(checked['status'], 'OK')
                self.assertEqual(checked['data']['cart_version'], before['cart_version'] + 1)
                late = await call(client, 'add_to_cart', {'dish_id':'d4', 'expected_cart_version':before['cart_version']})
                self.assertEqual(late['status'], 'REJECTED')
                self.assertEqual((await call(second, 'view_cart', {}))['data']['cart_version'], 0)
        asyncio.run(verify())

    def test_catalog_change_allows_repair_but_never_checkout(self):
        token = self.token(allergens=['peanut'])
        async def verify():
            async with self.client(token) as client:
                async def call(name, args):
                    result = await client.call_tool(name, args)
                    self.assertFalse(result.isError)
                    return result.structuredContent
                for dish_id in ('d1','d4'):
                    self.assertEqual((await call('add_to_cart',{'dish_id':dish_id}))['status'],'OK')
                preview = await call('preview_order',{})
                with sqlite3.connect(self.db) as db:
                    original = db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                    catalog = json.loads(original)
                    for dish in catalog[0]['dishes']:
                        if dish['id'] in ('d1','d4'):
                            dish['allergens'] = 'peanut'
                    db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(catalog),))
                try:
                    found = await call('search_restaurants',{})
                    self.assertEqual(found['data']['restaurants'],[])
                    self.assertEqual((await call('place_order',{'confirmation_id':preview['data']['confirmation_id']}))['status'],'REJECTED')
                    review = (await call('view_cart',{}))['data']
                    self.assertFalse(review['checkout_ready'])
                    self.assertIsNone(review['total_paise'])
                    self.assertEqual(review['listed_subtotal_paise'], 44900)
                    self.assertTrue(all(item['unit_price_paise'] is None for item in review['items']))
                    fenced = await call('add_to_cart', {'dish_id':'', 'operation':'fence'})
                    self.assertEqual(fenced['status'], 'OK')
                    self.assertFalse(fenced['data']['checkout_ready'])
                    self.assertEqual(fenced['data']['cart_version'], review['cart_version'] + 1)
                    self.assertEqual([item['dish_id'] for item in fenced['data']['items']], ['d1','d4'])
                    self.assertEqual((await call('add_to_cart',{'dish_id':'d1'}))['status'],'REJECTED')
                    repaired = await call('add_to_cart',{'dish_id':'d1','operation':'remove'})
                    self.assertFalse(repaired['data']['checkout_ready'])
                    self.assertEqual([item['dish_id'] for item in repaired['data']['items']],['d4'])
                    empty = await call('add_to_cart',{'dish_id':'d4','operation':'remove'})
                    self.assertEqual(empty['data']['items'],[])
                finally:
                    with sqlite3.connect(self.db) as db:
                        db.execute('UPDATE development_catalog SET restaurants=?',(original,))
        asyncio.run(verify())

    def test_staging_probe_exercises_disposable_checkout(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from tools.mcp_smoke import main

        output = StringIO()
        with redirect_stdout(output):
            asyncio.run(main(self.base, allow_http=True, checkout=True))
        self.assertIn('idempotent retry', output.getvalue())

    def test_dns_rebinding_protection(self):
        token = self.token()
        headers={'Authorization':'Bearer '+token, 'Host':'evil.example', 'Content-Type':'application/json', 'Accept':'application/json, text/event-stream'}
        self.assertEqual(httpx.post(self.base + '/mcp', headers=headers, json={}).status_code, 421)
        headers['Host'] = f'127.0.0.1:{self.port}'
        headers['Origin'] = 'http://evil.example'
        self.assertEqual(httpx.post(self.base + '/mcp', headers=headers, json={}).status_code, 403)
