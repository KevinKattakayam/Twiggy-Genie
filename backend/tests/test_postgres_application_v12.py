"""Opt-in real PostgreSQL application/official MCP acceptance; disposable DB only."""
import asyncio
import multiprocessing
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4
from hashlib import sha256
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def add_race(dsn,uid,token,op,position,ready,proceed,results):
    from unittest.mock import patch
    from backend import postgres_app_storage as storage
    os.environ.update(TWIGGY_POSTGRES_DSN=dsn,TWIGGY_POSTGRES_RECOVERY_EPOCH='1')
    original=storage._auth
    def synchronized(*args):
        if position=='before':ready.set();proceed.wait(15)
        result=original(*args)
        if position=='after':ready.set();proceed.wait(15)
        return result
    try:
        with patch.object(storage,'_auth',synchronized):
            storage.add(uid,sha256(token.encode()).hexdigest(),'d4',1,op,0)
        results.put('COMMITTED')
    except storage.Rejected:results.put('REJECTED')


def revoke_race(dsn,token,started,results):
    from backend import postgres_app_storage as storage
    os.environ.update(TWIGGY_POSTGRES_DSN=dsn,TWIGGY_POSTGRES_RECOVERY_EPOCH='1')
    started.set();storage.revoke(token);results.put('REVOKED')


@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Disposable PostgreSQL DSN not configured')
class PostgreSQLApplicationTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=str(Path(self.tmp.name)/'must-not-exist.sqlite3')
        with socket.socket() as s:s.bind(('127.0.0.1',0));self.port=s.getsockname()[1]
        self.url=f'http://127.0.0.1:{self.port}';self.start()

    def start(self):
        env={**os.environ,'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],
             'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1','TWIGGY_DEV_DB':self.db,'TWIGGY_PROVIDER':'demo','UVICORN_WS':'none',
             'TWIGGY_MCP_URL':self.url+'/mcp'}
        env.pop('TWIGGY_RECOVERY_REFERENCE',None)
        self.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(self.port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                if httpx.get(self.url+'/ready',timeout=.3).status_code==200:return
            except httpx.HTTPError:pass
            if self.proc.poll() is not None:break
            time.sleep(.1)
        raise RuntimeError('PostgreSQL application did not become ready.')

    def stop(self):
        self.proc.terminate();self.proc.wait(timeout=10)

    def tearDown(self):
        if self.proc.poll() is None:self.stop()
        self.tmp.cleanup()

    def test_authenticated_mcp_cart_restart_and_account_isolation(self):
        profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000}
        a=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        b=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        self.assertEqual(httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+a}).status_code,200)
        self.assertEqual(httpx.get(self.url+'/api/genie/state').status_code,401)
        op=uuid4().hex
        async def journey(token,add=False,plain=False):
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        async def call(name,args):
                            result=await session.call_tool(name,args)
                            self.assertFalse(result.isError)
                            return result.structuredContent
                        if add:
                            listing=await call('search_restaurants',{});self.assertEqual(listing['status'],'OK')
                            menu=await call('get_menu',{'restaurant_id':'r1'});self.assertEqual(menu['status'],'OK')
                            self.assertEqual((await call('view_cart',{}))['data']['cart_version'],0)
                            incomplete=await call('add_to_cart',{'dish_id':'d4','operation_id':uuid4().hex})
                            self.assertEqual(incomplete['status'],'REJECTED')
                            args={'dish_id':'d4','quantity':1,'operation_id':op,'expected_cart_version':0}
                            first=await call('add_to_cart',args);self.assertEqual(first['status'],'OK')
                            retry=await call('add_to_cart',args);self.assertTrue(retry['data']['operation']['replayed'])
                            conflict=await call('add_to_cart',{**args,'quantity':2});self.assertEqual(conflict['status'],'REJECTED')
                            stale=await call('add_to_cart',{**args,'operation_id':uuid4().hex});self.assertEqual(stale['status'],'REJECTED')
                            self.assertEqual((await call('preview_order',{}))['status'],'OK')
                        if plain:self.assertEqual((await call('add_to_cart',{'dish_id':'d4'}))['status'],'OK')
                        return await call('view_cart',{})
        asyncio.run(journey(a,True))
        self.assertEqual(asyncio.run(journey(b))['data']['items'],[])
        self.assertEqual(asyncio.run(journey(b,plain=True))['data']['cart_version'],1)
        self.stop();self.start()
        result=asyncio.run(journey(a))['data']
        self.assertEqual(result['cart_version'],1)
        self.assertEqual([(x['dish_id'],x['quantity']) for x in result['items']],[('d4',1)])
        self.assertFalse(Path(self.db).exists())

    def test_account_signup_login_logout(self):
        username='p'+uuid4().hex[:20];password='synthetic-password-12345'
        profile={'diet':'veg','allergens':[],'city':'Pune','budget':1000,'address':'Synthetic'}
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as client:
            self.assertEqual(client.post('/api/genie/signup',json={'username':username,'password':password,'profile':profile}).status_code,202)
            self.stop();self.start()
            self.assertEqual(client.post('/api/genie/login',json={'username':username,'password':password}).status_code,200)
            self.assertIn('twiggy_session',client.cookies)
            self.assertEqual(client.post('/api/genie/logout',json={}).status_code,200)

    def test_account_profile_and_current_order_restrictions(self):
        """Actual HTTP profile writes and direct-MCP restriction enforcement."""
        username='p'+uuid4().hex[:20];credentials={'username':username,'password':'synthetic-password-12345'}
        profile={'diet':'veg','allergens':[],'city':'Pune','budget':1000,'address':'Synthetic'}
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as client:
            self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
            self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
            changed={**profile,'diet':'jain','allergens':['peanut'],'budget':500,'latitude':18.52,'longitude':73.856}
            result=client.post('/api/genie/profile',json=changed)
            self.assertEqual(result.status_code,200,result.text)
            state=client.get('/api/genie/state');self.assertEqual(state.status_code,200,state.text)
            self.assertEqual(state.json()['profile']['diet'],'jain')
            self.assertEqual(state.json()['profile']['allergens'],['peanut'])
            self.assertEqual(state.json()['cart']['cart_version'],1)
            self.stop();self.start()
            self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
            self.assertEqual(client.get('/api/genie/state').json()['profile']['budget'],500)
        token=httpx.post(self.url+'/api/eval/token',json={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000}).json()['token']
        async def restrictions():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        async def call(name,args):
                            response=await session.call_tool(name,args);self.assertFalse(response.isError);return response.structuredContent
                        result=await call('add_to_cart',{'dish_id':'','operation':'restrict','expected_cart_version':0,
                                                        'request_allergens':['soy'],'max_spice_level':2})
                        self.assertEqual(result['status'],'OK')
                        current=(await call('view_cart',{}))['data'];self.assertEqual(current['cart_version'],1)
                        self.assertEqual(current['constraints']['max_spice_level'],2)
                        self.assertIsNone(current['constraints']['min_spice_level'])
                        self.assertFalse(current['constraints']['spice_required'])
                        self.assertIn('soy',current['constraints']['request_allergens'])
                        self.assertEqual((await call('add_to_cart',{'dish_id':'d4'}))['status'],'REJECTED')
                        self.assertEqual((await call('add_to_cart',{'dish_id':'','operation':'restrict','min_spice_level':4}))['status'],'REJECTED')
                        self.assertEqual((await call('add_to_cart',{'dish_id':'','operation':'restrict','expected_cart_version':0,'request_allergens':['milk']}))['status'],'REJECTED')
        asyncio.run(restrictions())
        self.stop();self.start()
        async def after_restart():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize();result=await session.call_tool('view_cart',{})
                        return result.structuredContent['data']
        persisted=asyncio.run(after_restart())
        self.assertEqual(persisted['constraints']['max_spice_level'],2)
        self.assertIn('soy',persisted['constraints']['request_allergens'])

    def test_maximum_does_not_resolve_existing_qualitative_spice(self):
        token=httpx.post(self.url+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':1000}).json()['token']
        async def journey():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        async def call(name,args):
                            result=await session.call_tool(name,args);self.assertFalse(result.isError)
                            return result.structuredContent
                        qualitative=await call('add_to_cart',{'dish_id':'','operation':'restrict','expected_cart_version':0,'spice_required':True})
                        self.assertTrue(qualitative['data']['constraints']['spice_required'])
                        maximum=await call('add_to_cart',{'dish_id':'','operation':'restrict','expected_cart_version':1,'max_spice_level':3})
                        self.assertEqual(maximum['status'],'OK')
                        constraints=maximum['data']['constraints']
                        self.assertTrue(constraints['spice_required'])
                        self.assertIsNone(constraints['min_spice_level'])
                        self.assertEqual(constraints['max_spice_level'],3)
                        self.assertEqual((await call('search_restaurants',{}))['data']['restaurants'],[])
                        self.assertEqual((await call('add_to_cart',{'dish_id':'d4'}))['status'],'REJECTED')
                        minimum=await call('add_to_cart',{'dish_id':'','operation':'restrict','expected_cart_version':2,'min_spice_level':2})
                        self.assertEqual(minimum['status'],'OK')
                        self.assertFalse(minimum['data']['constraints']['spice_required'])
                        self.assertEqual(minimum['data']['constraints']['min_spice_level'],2)
                        self.assertEqual(minimum['data']['constraints']['max_spice_level'],3)
        asyncio.run(journey())

    def test_profile_revision_invalidates_preview_and_revocation_blocks_update(self):
        from backend import accounts,postgres_app_storage as storage
        from unittest.mock import patch
        token=httpx.post(self.url+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':1000}).json()['token']
        uid=httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
        digest=sha256(token.encode()).hexdigest();dsn=os.environ['TWIGGY_TEST_POSTGRES_DSN']
        profile=accounts.Profile(diet='veg',allergens=['milk'],city='Pune',budget=900,address='Synthetic')
        with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':dsn,'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
            storage.add(uid,digest,'d4',1,uuid4().hex,0)
            confirmation=storage.preview(uid,digest)['confirmation_id']
            result=storage.update_profile(uid,digest,profile)
            self.assertFalse(result['cart_cleared'])
            with self.assertRaises(storage.Rejected):storage.place(uid,digest,confirmation,None)
            self.assertEqual(storage.cart(uid,digest)['cart_version'],2)
            storage.revoke(token)
            with self.assertRaises(storage.Rejected):storage.update_profile(uid,digest,profile)

    def test_placement_resets_temporary_restrictions_not_account_policy(self):
        profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000}
        token=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        async def journey():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        async def call(name,args):
                            result=await session.call_tool(name,args);self.assertFalse(result.isError)
                            return result.structuredContent
                        restricted=await call('add_to_cart',{'dish_id':'','operation':'restrict',
                            'expected_cart_version':0,'request_allergens':['soy']})
                        self.assertEqual(restricted['status'],'OK')
                        self.assertIn('soy',restricted['data']['constraints']['request_allergens'])
                        added=await call('add_to_cart',{'dish_id':'d4','operation_id':uuid4().hex,'expected_cart_version':1})
                        self.assertEqual(added['status'],'OK')
                        preview=(await call('preview_order',{}))['data']['confirmation_id']
                        placed=await call('place_order',{'confirmation_id':preview})
                        self.assertEqual(placed['status'],'OK')
                        repeated=await call('place_order',{'confirmation_id':preview})
                        self.assertEqual(repeated['data']['order_id'],placed['data']['order_id'])
                        self.assertTrue(repeated['data']['retry'])
                        current=(await call('view_cart',{}))['data']
                        self.assertEqual(current['items'],[])
                        self.assertEqual(current['constraints']['request_allergens'],[])
                        self.assertEqual(current['cart_version'],3)
        asyncio.run(journey())
        saved=httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token})
        self.assertEqual(saved.status_code,200);self.assertEqual(saved.json()['allergens'],['peanut'])

    def test_direct_mcp_checkout_edit_and_recovery(self):
        profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':10000}
        token=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        other=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        async def journey():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        async def call(name,args):
                            result=await session.call_tool(name,args);self.assertFalse(result.isError);return result.structuredContent
                        add={'dish_id':'d4','quantity':1,'operation_id':uuid4().hex,'expected_cart_version':0}
                        self.assertEqual((await call('add_to_cart',add))['status'],'OK')
                        stale=(await call('preview_order',{}))['data']['confirmation_id']
                        edit={'dish_id':'d4','operation':'set','quantity':2,'operation_id':uuid4().hex,'expected_cart_version':1}
                        self.assertEqual((await call('add_to_cart',edit))['status'],'OK')
                        self.assertTrue((await call('add_to_cart',edit))['data']['operation']['replayed'])
                        self.assertEqual((await call('place_order',{'confirmation_id':stale}))['status'],'REJECTED')
                        removal={'dish_id':'d4','operation':'remove','operation_id':uuid4().hex,'expected_cart_version':2}
                        self.assertEqual((await call('add_to_cart',removal))['status'],'OK')
                        self.assertTrue((await call('add_to_cart',removal))['data']['operation']['replayed'])
                        self.assertEqual((await call('add_to_cart',{'dish_id':'d4','quantity':20,'operation_id':uuid4().hex,'expected_cart_version':3}))['status'],'OK')
                        preview=(await call('preview_order',{}))['data'];confirmation=preview['confirmation_id']
                        self.assertTrue(preview['high_value_acknowledgement_required'])
                        self.assertEqual((await call('place_order',{'confirmation_id':confirmation}))['status'],'REJECTED')
                        placed=await call('place_order',{'confirmation_id':confirmation,'high_value_acknowledged_total_paise':preview['preview']['total_paise']})
                        self.assertEqual(placed['status'],'OK');order=placed['data']['order_id']
                        self.assertTrue((await call('place_order',{'confirmation_id':confirmation}))['data']['retry'])
                        self.assertEqual((await call('track_order',{'order_id':order}))['data']['state'],'PLACED')
                        op=uuid4().hex
                        self.assertEqual((await call('cancel_order',{'order_id':order,'operation_id':op}))['data']['state'],'CANCELLED')
                        self.assertTrue((await call('cancel_order',{'order_id':order,'operation_id':op}))['data']['operation']['replayed'])
                        return order
        order=asyncio.run(journey())
        async def check_other():
            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+other}) as client:
                async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        result=await session.call_tool('track_order',{'order_id':order})
                        self.assertEqual(result.structuredContent['status'],'REJECTED')
        asyncio.run(check_other())
        self.stop();self.start()
        from backend import postgres_app_storage as storage
        from unittest.mock import patch
        uid=httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
        with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
            self.assertEqual(storage.track(uid,sha256(token.encode()).hexdigest(),order_id=order)['state'],'CANCELLED')

    def test_concurrent_checkout_and_expired_confirmation(self):
        from backend import postgres_app_storage as storage
        token=httpx.post(self.url+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Pune','budget':1000}).json()['token']
        dsn=os.environ['TWIGGY_TEST_POSTGRES_DSN']
        async def run():
            async def call(name,args):
                async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                    async with streamable_http_client(self.url+'/mcp',http_client=client) as (reader,writer,_):
                        async with ClientSession(reader,writer) as session:
                            await session.initialize();result=await session.call_tool(name,args)
                            self.assertFalse(result.isError);return result.structuredContent
            self.assertEqual((await call('add_to_cart',{'dish_id':'d4'}))['status'],'OK')
            expired=(await call('preview_order',{}))['data']['confirmation_id']
            with storage.connection(dsn) as db,storage.transaction(db):
                db.params('UPDATE twiggy_app_v1.confirmations SET expires_at=0 WHERE token_hash=$1',(sha256(expired.encode()).hexdigest(),))
            self.assertEqual((await call('place_order',{'confirmation_id':expired}))['status'],'REJECTED')
            confirmation=(await call('preview_order',{}))['data']['confirmation_id']
            first,second=await asyncio.gather(call('place_order',{'confirmation_id':confirmation}),call('place_order',{'confirmation_id':confirmation}))
            self.assertEqual((first['status'],second['status']),('OK','OK'))
            self.assertEqual(first['data']['order_id'],second['data']['order_id'])
            self.assertEqual({first['data']['retry'],second['data']['retry']},{False,True})
            with storage.connection(dsn) as db,storage.transaction(db):
                rows=db.params('SELECT count(*) FROM twiggy_app_v1.orders WHERE confirmation_hash=$1',(sha256(confirmation.encode()).hexdigest(),))
                self.assertEqual(int(rows[0][0]),1)
        asyncio.run(run())

    def test_competing_process_revocation_order_and_revision_conflicts(self):
        profile={'diet':'veg','allergens':[],'city':'Pune','budget':1000}
        dsn=os.environ['TWIGGY_TEST_POSTGRES_DSN'];ctx=multiprocessing.get_context('spawn')
        for position,expected in [('before','REJECTED'),('after','COMMITTED')]:
            token=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
            uid=httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
            ready=ctx.Event();proceed=ctx.Event();started=ctx.Event();results=ctx.Queue()
            worker=ctx.Process(target=add_race,args=(dsn,uid,token,uuid4().hex,position,ready,proceed,results));worker.start()
            revoker=None
            try:
                self.assertTrue(ready.wait(15))
                revoker=ctx.Process(target=revoke_race,args=(dsn,token,started,results));revoker.start()
                self.assertTrue(started.wait(15))
                if position=='before':
                    self.assertEqual(results.get(timeout=15),'REVOKED')
                proceed.set()
                first=results.get(timeout=15)
                if position=='before':self.assertEqual(first,expected)
                else:self.assertEqual({first,results.get(timeout=15)},{expected,'REVOKED'})
                worker.join(10);revoker.join(10)
                self.assertEqual(worker.exitcode,0);self.assertEqual(revoker.exitcode,0)
                self.assertEqual(httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token}).status_code,401)
            finally:
                proceed.set()
                for p in (worker,revoker):
                    if p is not None and p.is_alive():p.kill();p.join(5)
                results.close()
        # Both processes observe the same initial revision. Only one commits.
        token=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        uid=httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
        ready=[ctx.Event(),ctx.Event()];proceed=ctx.Event();results=ctx.Queue()
        workers=[ctx.Process(target=add_race,args=(dsn,uid,token,uuid4().hex,'before',ready[i],proceed,results)) for i in range(2)]
        for worker in workers:worker.start()
        try:
            self.assertTrue(all(event.wait(15) for event in ready));proceed.set()
            self.assertEqual({results.get(timeout=15),results.get(timeout=15)},{'COMMITTED','REJECTED'})
            for worker in workers:worker.join(10);self.assertEqual(worker.exitcode,0)
        finally:
            proceed.set()
            for worker in workers:
                if worker.is_alive():worker.kill();worker.join(5)
            results.close()

    def test_epoch_change_blocks_old_operation_replay(self):
        from unittest.mock import patch
        from backend import postgres_app_storage as storage
        profile={'diet':'veg','allergens':[],'city':'Pune','budget':1000}
        token=httpx.post(self.url+'/api/eval/token',json=profile).json()['token']
        uid=httpx.get(self.url+'/api/profile',headers={'Authorization':'Bearer '+token}).json()['id']
        digest=sha256(token.encode()).hexdigest();op=uuid4().hex;dsn=os.environ['TWIGGY_TEST_POSTGRES_DSN']
        with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':dsn,'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
            storage.add(uid,digest,'d4',1,op,0)
            confirmation=storage.preview(uid,digest)['confirmation_id']
            order=storage.place(uid,digest,confirmation,None)['order_id']
            try:
                with storage.connection(dsn) as db,storage.transaction(db):
                    db.static('UPDATE twiggy_app_v1.recovery SET epoch=2 WHERE singleton=TRUE')
                with self.assertRaises(storage.Rejected):storage.cart(uid,digest,op)
                with patch.dict(os.environ,{'TWIGGY_POSTGRES_RECOVERY_EPOCH':'2'}):
                    self.assertEqual(storage.cart(uid,digest,op),{'status':'UNKNOWN'})
                    with self.assertRaises(storage.Rejected):storage.add(uid,digest,'d4',1,op,0)
                    with self.assertRaises(storage.Rejected):storage.cancel(uid,digest,order)
            finally:
                with storage.connection(dsn) as db,storage.transaction(db):
                    db.static('UPDATE twiggy_app_v1.recovery SET epoch=1 WHERE singleton=TRUE')
