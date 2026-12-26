"""Owner-only, read-only provider usage visibility; unknown is never released."""
from hashlib import sha256
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import httpx
from fastapi import FastAPI, Request, Response
from backend import durable_provider_attempts as journal, genie
from backend.dev_api import connect
from backend.tests.test_request_checkpoint import make_db

TOKEN='synthetic-provider-owner-token'
OTHER='synthetic-provider-other-token'
WORKFLOW='synthetic_workflow_usage_01'

app=FastAPI();app.include_router(genie.router)
@app.post('/test/session/{uid}')
async def test_session(uid:int,request:Request,response:Response):
    genie.set_session(response,request,uid,TOKEN if uid==1 else OTHER,{'city':'synthetic'})
    return {'ok':True}


class ProviderUsageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=str(Path(self.tmp.name)/'provider.sqlite');make_db(self.db)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500)])
            db.executemany('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',[(sha256(TOKEN.encode()).hexdigest(),1),(sha256(OTHER.encode()).hexdigest(),2)])
        journal.create(self.db,WORKFLOW,1,'synthetic-session',None,time.time()+120,3,None)
        self.first=journal.reserve(self.db,WORKFLOW,1,'synthetic-session',None,'groq','synthetic-model',30,20)
        journal.transition(self.db,WORKFLOW,1,'synthetic-session',None,self.first,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
        journal.transition(self.db,WORKFLOW,1,'synthetic-session',None,self.first,'RESPONSE_RECEIVED','REPORTED',(11,7))
        self.second=journal.reserve(self.db,WORKFLOW,1,'synthetic-session',None,'openai','synthetic-model',40,30)
        journal.transition(self.db,WORKFLOW,1,'synthetic-session',None,self.second,'DISPATCH_POSSIBLE','USAGE_UNKNOWN')

    async def test_http_owner_and_revoked_token_are_checked(self):
        with patch.object(genie,'DB',self.db):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as owner, \
                       httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as other:
                await owner.post('/test/session/1');await other.post('/test/session/2')
                path='/api/genie/provider-workflows/'+WORKFLOW+'/usage'
                result=await owner.get(path);self.assertEqual(result.status_code,200)
                value=result.json();self.assertTrue(value['unknown_usage']);self.assertFalse(value['automatic_release'])
                self.assertFalse(value['estimate_is_billing_limit']);self.assertEqual(len(value['attempts']),2)
                self.assertEqual(value['attempts'][0]['reported_input'],11)
                self.assertIsNone(value['attempts'][1]['reported_input'])
                self.assertEqual((await other.get(path)).status_code,404)
                with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE user_id=1')
                self.assertEqual((await owner.get(path)).status_code,404)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM provider_attempts_v1 WHERE attempt_id=?',(self.second,)).fetchone()[0],'USAGE_UNKNOWN')

    async def test_absent_and_cross_owner_workflows_do_not_disclose(self):
        with self.assertRaises(journal.AdmissionError):journal.usage_owner(self.db,2,WORKFLOW,OTHER)
        with self.assertRaises(journal.AdmissionError):journal.usage_owner(self.db,1,'synthetic_missing_workflow',TOKEN)
