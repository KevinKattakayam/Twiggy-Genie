"""Synchronized ASGI HTTP race; test-only instrumentation, no production hooks."""
import asyncio
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import httpx
from fastapi import FastAPI
from backend import commerce, genie, meal_intent, recovery
from backend.dev_api import connect, initialize


class HttpRaceTest(unittest.TestCase):
    def test_competing_reviewed_requirement_changes_overlap_at_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/'race.sqlite');initialize(db)
            with connect(db) as conn:
                conn.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL, dish_id TEXT NOT NULL, quantity INTEGER NOT NULL, PRIMARY KEY(user_id,dish_id))')
                conn.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',1000)")
            fixture=json.loads((Path(__file__).parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']
            commerce.setup(db,fixture)
            meal_intent.edit(db,1,{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            with connect(db) as conn:version=commerce.settings(conn,1)['version']
            app=FastAPI();app.include_router(genie.router)
            ids=('race-session-a','race-session-b')
            for sid in ids:genie.SESSIONS[sid]={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            async def request(sid,path,payload):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',
                                             headers={'X-Twiggy-Request':'1'},cookies={'twiggy_session':sid}) as client:
                    response=await client.post('/api/genie/'+path,json=payload)
                    response.raise_for_status();return response.json()
            try:
                with patch.object(genie,'DB',db):
                    reviews=[]
                    for sid,qty in zip(ids,(2,3)):
                        payload={'expected_revision':1,'expected_cart_version':version,'operations':[{'expected_revision':1,
                            'operation':'set_quantity','slot_id':'meal','quantity':qty}]}
                        reviews.append(asyncio.run(request(sid,'meal-intent/review/batch',payload)))
                    barrier=threading.Barrier(2,timeout=8);attempts=[];lock=threading.Lock()
                    class TracedConnection:
                        def __init__(self,path):self.connection=connect(path)
                        def __getattr__(self,name):return getattr(self.connection,name)
                        def __enter__(self):self.connection.__enter__();return self
                        def __exit__(self,*args):return self.connection.__exit__(*args)
                        def execute(self,sql,*args):
                            if sql=='BEGIN IMMEDIATE':
                                with lock:attempts.append(threading.get_ident())
                                barrier.wait()
                            return self.connection.execute(sql,*args)
                    def apply(i):return asyncio.run(request(ids[i],'meal-intent/review/apply',{'review_id':reviews[i]['review_id']}))
                    with patch.object(meal_intent,'connect',side_effect=TracedConnection),ThreadPoolExecutor(max_workers=2) as pool:
                        results=list(pool.map(apply,(0,1)))
                    self.assertEqual(len(set(attempts)),2)
                    self.assertEqual(sorted(r['status'] for r in results),['OK','REJECTED'])
                    state=meal_intent.read(db,1);self.assertEqual(state['revision'],2)
                    self.assertIn(state['slots'][0]['quantity'],(2,3))
                    self.assertEqual(commerce.view(db,1,fixture)['items'],[])
            finally:
                for sid in ids:genie.SESSIONS.pop(sid,None)

    def test_duplicate_checkout_overlapping_asgi_requests_persist_one_order(self):
        from contextlib import asynccontextmanager
        from hashlib import sha256
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/'checkout.sqlite');initialize(db)
            with connect(db) as conn:
                conn.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL, dish_id TEXT NOT NULL, quantity INTEGER NOT NULL, PRIMARY KEY(user_id,dish_id))')
                conn.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',1000)")
                conn.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,1)',(sha256(b'synthetic-bearer').hexdigest(),))
                conn.execute("INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(1,'d4',1)")
            fixture=json.loads((Path(__file__).parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']
            commerce.setup(db,fixture);recovery.setup(db)
            pending=commerce.preview(db,1,fixture);pending['review_id']='synthetic-review'
            app=FastAPI();app.include_router(genie.router);ids=('checkout-a','checkout-b')
            for sid in ids:genie.SESSIONS[sid]={'uid':1,'token':'synthetic-bearer','lock':asyncio.Lock(),
                'approval':'AWAITING_ORDER_APPROVAL','pending':dict(pending)}
            async def request(sid):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',
                    headers={'X-Twiggy-Request':'1'},cookies={'twiggy_session':sid}) as client:
                    response=await client.post('/api/genie/approve',json={'stage':'order','review_id':'synthetic-review'})
                    response.raise_for_status();return response.json()
            @asynccontextmanager
            async def fake_client(_token):yield object()
            async def fake_call(_mcp,name,args):
                if name=='place_order':return {'status':'OK','data':commerce.place(db,1,fixture,args['confirmation_id'])}
                if name=='view_cart':return {'status':'OK','data':commerce.view(db,1,fixture)}
                raise AssertionError(name)
            barrier=threading.Barrier(2,timeout=8);attempts=[];lock=threading.Lock();save=recovery.save
            def gated_save(*args,**kwargs):
                with lock:attempts.append(threading.get_ident())
                barrier.wait();return save(*args,**kwargs)
            try:
                with patch.object(genie,'DB',db),patch.object(genie,'client',fake_client),patch.object(genie,'call',fake_call), \
                     patch.object(recovery,'save',side_effect=gated_save),ThreadPoolExecutor(max_workers=2) as pool:
                    results=list(pool.map(lambda sid:asyncio.run(request(sid)),ids))
                self.assertEqual(len(set(attempts)),2)
                self.assertTrue(all(r['status'] in ('OK','BLOCKED') for r in results),results)
                self.assertTrue(any(r['status']=='OK' for r in results),results)
                with connect(db) as conn:
                    self.assertEqual(conn.execute('SELECT count(*) FROM orders WHERE user_id=1').fetchone()[0],1)
                    self.assertEqual(conn.execute('SELECT count(*) FROM cart_items WHERE user_id=1').fetchone()[0],0)
                result=commerce.place(db,1,fixture,pending['confirmation_id'])
                self.assertTrue(result['retry'])
                with connect(db) as conn:self.assertEqual(conn.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            finally:
                for sid in ids:genie.SESSIONS.pop(sid,None)
