"""Synthetic integration of metered interpretation and reviewed draft creation."""
import asyncio
from contextlib import closing
import json
import os
import unittest
from unittest.mock import patch
from fastapi import HTTPException
from starlette.requests import Request
from backend import genie, request_store
from backend.dev_api import connect
from backend.tests import test_customer_preferences as fixture

class MultilingualApplicationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.PreferencesTest.setUp(self)
        self.request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/multilingual/interpret','query_string':b'','headers':[]})
        self.owner={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW','expires_at':9999999999}
    def tearDown(self):fixture.PreferencesTest.tearDown(self)
    async def test_metered_review_creates_owner_bound_non_authorizing_draft(self):
        async def provider(http,key,model,messages,tools):
            self.assertEqual(len(tools),1)
            self.assertEqual(tools[0]['function']['name'],'propose_customer_requirements')
            arguments={'requirements':[{'field':'diet','value':'veg','evidence':'shakahari'}, {'field':'quantity','value':2,'evidence':'do'}]}
            return {'role':'assistant','tool_calls':[{'type':'function','function':{'name':'propose_customer_requirements','arguments':json.dumps(arguments)}}]}, {'prompt_tokens':40,'completion_tokens':20}
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner),patch.object(genie,'resilient_groq_complete',side_effect=provider),patch.dict(os.environ,{'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'synthetic-test-key','GROQ_MODEL':'synthetic-test-model'}):
            draft=await genie.multilingual_interpret(genie.MultilingualInterpretation(message='do shakahari meals'),self.request,'1','owner-session')
            self.assertEqual(draft['status'],'REVIEW_REQUIRED')
            self.assertEqual(draft['authorization'],'NOT_GRANTED')
            body=genie.MultilingualReview(review_id=draft['review_id'],food_query='millet',requirements=[genie.ReviewedSearchRequirement(field='diet',value='veg'),genie.ReviewedSearchRequirement(field='quantity',value=2)])
            saved=await genie.multilingual_review(body,self.request,'1','owner-session')
            self.assertFalse(saved['cart_changed']);self.assertFalse(saved['selection_authorized'])
            state=request_store.read(self.db,1,saved['request_id'])['state']
            self.assertEqual({x['field'] for x in state['requirements']},{'diet','quantity'})
            self.assertEqual(state['search']['food_query'],'millet')
            with self.assertRaises(HTTPException):await genie.multilingual_review(body,self.request,'1','owner-session')
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT state,reported_input,reported_output FROM provider_attempts_v1').fetchall(),[('REPORTED',40,20)])
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    async def test_stale_and_cross_session_review_rejected(self):
        from backend import proposals
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner):
            self.owner['multilingual_review']={'id':'synthetic_review_123456','fingerprint':proposals.clarification_fingerprint(self.db,1),'created':__import__('time').monotonic(),'unresolved':['interpretation_review']}
            with connect(self.db) as db:db.execute("UPDATE users SET allergens='[\"peanut\"]' WHERE id=1")
            body=genie.MultilingualReview(review_id='synthetic_review_123456',requirements=[])
            with self.assertRaises(HTTPException) as rejected:await genie.multilingual_review(body,self.request,'1','owner-session')
            self.assertEqual(rejected.exception.status_code,409)
            other={'uid':2,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            with patch.object(genie,'session_for',return_value=other):
                with self.assertRaises(HTTPException):await genie.multilingual_review(body,self.request,'1','other-session')

    async def test_qualitative_spice_survives_max_only_review(self):
        from backend import proposals
        import time
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner):
            for index,field in enumerate(('max_spice_level','min_spice_level')):
                review_id='synthetic_review_spice_'+str(index)
                self.owner['multilingual_review']={'id':review_id,'fingerprint':proposals.clarification_fingerprint(self.db,1),'created':time.monotonic(),'unresolved':['interpretation_review','qualitative_spice']}
                body=genie.MultilingualReview(review_id=review_id,requirements=[genie.ReviewedSearchRequirement(field=field,value=2)])
                saved=await genie.multilingual_review(body,self.request,'1','owner-session')
                state=request_store.read(self.db,1,saved['request_id'])['state']
                self.assertEqual(state['search']['spice_required'],field=='max_spice_level')
                self.assertEqual('qualitative_spice' in state['unresolved'],field=='max_spice_level')
