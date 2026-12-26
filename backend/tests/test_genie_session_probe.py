"""In-process HTTP handler checks; synthetic sessions and mocked MCP."""
import time
import tempfile
import unittest
from pathlib import Path
from contextlib import asynccontextmanager
from unittest.mock import patch
import httpx
from fastapi import FastAPI, Request, Response
from backend import genie, request_store, request_intelligence, food_continuation
from backend.dev_api import initialize, connect

app=FastAPI()
app.include_router(genie.router)
@app.post('/test/session/{uid}')
async def synthetic_session(uid:int,request:Request,response:Response):
    genie.set_session(response,request,uid,f'token-{uid}',{'city':f'city-{uid}'})
    return {'ok':True}

class SessionProbeTest(unittest.IsolatedAsyncioTestCase):
    async def test_request_restore_is_owner_bound_and_never_revives_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/'test.sqlite'); initialize(db)
            with connect(db) as conn:
                conn.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                                 [(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500)])
            state=request_intelligence.from_food_continuation(food_continuation.FoodContinuation(requested_diet='veg'),1)
            draft=request_store.create(db,1,state.model_dump())
            with patch.object(genie,'DB',db):
                transport=httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport,base_url='http://test') as first, \
                           httpx.AsyncClient(transport=transport,base_url='http://test') as second, \
                           httpx.AsyncClient(transport=transport,base_url='http://test') as renewed:
                    path='/api/genie/requests/'+draft['request_id']
                    self.assertEqual((await first.get(path)).status_code,401)
                    await first.post('/test/session/1'); await second.post('/test/session/2'); await renewed.post('/test/session/1')
                    self.assertEqual((await second.get(path)).status_code,404)
                    response=await renewed.get(path)
                    self.assertEqual(response.status_code,200)
                    self.assertTrue(response.json()['requires_fresh_search'])
                    self.assertFalse(response.json()['selection_authorized'])
                    self.assertEqual(response.json()['revision'],1)
                    self.assertNotIn('recommendation_context',genie.SESSIONS[renewed.cookies.get('twiggy_session')])
    async def test_unauthenticated_restore_expiry_logout_and_owner_isolation(self):
        @asynccontextmanager
        async def fake_client(token): yield token
        async def fake_view(token): return {'items':[{'owner':token}]}
        with patch.object(genie,'client',fake_client), patch.object(genie,'view',side_effect=fake_view), \
             patch.object(genie,'cart_scope',side_effect=lambda uid:f'scope-{uid}'), \
             patch.object(genie.contract_recovery,'status',return_value='CLEAR'), \
             patch.object(genie.recovery,'lookup',return_value={'status':'CLEAR'}), \
             patch.object(genie.proposals,'advance_scope'):
            transport=httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport,base_url='http://test') as first, httpx.AsyncClient(transport=transport,base_url='http://test') as second:
                self.assertEqual((await first.get('/api/genie/state',headers={'X-Twiggy-Session-Probe':'1'})).status_code,401)
                await first.post('/test/session/1');await second.post('/test/session/2')
                a=await first.get('/api/genie/state',headers={'X-Twiggy-Session-Probe':'1'})
                b=await second.get('/api/genie/state')
                self.assertEqual(a.status_code,200);self.assertEqual(b.status_code,200)
                self.assertEqual(a.json()['cart_scope'],'scope-1');self.assertEqual(b.json()['cart_scope'],'scope-2')
                self.assertNotEqual(a.json()['cart'],b.json()['cart'])
                sid=first.cookies.get('twiggy_session')
                self.assertEqual((await first.post('/api/genie/logout',headers={'X-Twiggy-Request':'1'})).status_code,200)
                self.assertEqual((await first.get('/api/genie/state')).status_code,401)
                self.assertEqual((await second.get('/api/genie/state')).status_code,200)
                self.assertNotIn(sid,genie.SESSIONS)
                second_sid=second.cookies.get('twiggy_session');genie.SESSIONS[second_sid]['expires_at']=time.time()-1
                self.assertEqual((await second.get('/api/genie/state')).status_code,410)
                self.assertNotIn(second_sid,genie.SESSIONS)
