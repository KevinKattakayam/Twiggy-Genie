"""Owner-scoped explicit preferences and verified recommendation ranking."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from backend import customer_preferences as prefs, recommendation_assurance as assurance
from backend.catalog import mapped_records, validate_canonical
from backend.dev_api import connect
from tools.import_catalog import _database

FIXTURE=Path(__file__).resolve().parents[2]/'data/fixtures/independent_catalog'

class PreferencesTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.db=str(Path(self.temp.name)/'test.sqlite3')
        raw={name:json.loads((FIXTURE/(name+'.json')).read_text()) for name in ('restaurants','dishes')}
        mapping=json.loads((FIXTURE/'mapping.json').read_text())
        catalog=validate_canonical(mapped_records(raw,mapping),source='independent-synthetic-v1',availability_policy='strict')[0]
        _database(self.db,catalog,'independent-synthetic-v1','synthetic')
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'nonveg','[]','Mysuru',500),(2,'jain','["peanut"]','Mysuru',500)])
    def tearDown(self): self.temp.cleanup()
    def test_isolation_delete_and_stale_revision(self):
        saved=prefs.save(self.db,1,{'expected_revision':0,'enabled':True,'cuisines':['Coastal'],'preferred_spice':2})
        self.assertEqual(saved['revision'],1); self.assertEqual(prefs.read(self.db,2)['revision'],0)
        with self.assertRaises(prefs.PreferenceConflict):prefs.save(self.db,1,{'expected_revision':0,'enabled':True})
        deleted=prefs.delete(self.db,1,1)
        self.assertEqual((deleted['revision'],deleted['enabled'],deleted['cuisines']),(2,False,[]))
        with self.assertRaises(prefs.PreferenceConflict):prefs.save(self.db,1,{'expected_revision':0,'enabled':True})
        self.assertEqual(prefs.read(self.db,1),deleted)
    def test_concurrent_updates_only_one_commits(self):
        def update(spice):
            try:return prefs.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_spice':spice})['revision']
            except prefs.PreferenceConflict:return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(update,[2,4]))
        self.assertCountEqual(results,[1,'conflict'])
    def test_expired_preferences_disabled(self):
        import time
        expires=time.time()+120
        prefs.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_spice':2,'expires_at':expires})
        with closing(connect(self.db)) as db: self.assertFalse(prefs.read_in_transaction(db,1,now=expires)['enabled'])
    def test_preferences_rank_only_after_safety_verification(self):
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
        session={'uid':1}; ref=assurance.issue(self.db,session,results,now=10)
        request={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        baseline=assurance.verify(self.db,session,request,now=11)['candidates']
        prefs.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_spice':2})
        ranked=assurance.verify(self.db,session,request,now=11)['candidates']
        self.assertEqual({r['candidate_id']:r['status'] for r in ranked},{r['candidate_id']:r['status'] for r in baseline})
        self.assertEqual(ranked[0]['spice_level'],2)
        restricted={'uid':2}; ref=assurance.issue(self.db,restricted,results,now=10)
        prefs.save(self.db,2,{'expected_revision':0,'enabled':True,'preferred_spice':4})
        rows=assurance.verify(self.db,restricted,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=11)['candidates']
        self.assertEqual(rows[0]['status'],'VERIFIED')
        self.assertEqual(next(row for row in rows if row['candidate_id']=='ck-100')['status'],'REJECTED')

    def test_preferred_subtotal_considers_the_existing_cart(self):
        from backend import commerce
        with closing(connect(self.db)) as db:catalog=commerce.catalog(db)
        commerce.update_cart(self.db,1,catalog,'ck-100',1,'add',None,None,None,None,False)
        prefs.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_budget_paise':35500})
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-103','ck-105')]}]}
        session={'uid':1};ref=assurance.issue(self.db,session,results,now=10)
        rows=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=11)['candidates']
        self.assertEqual([row['candidate_id'] for row in rows],['ck-105','ck-103'])
        self.assertEqual([row['cart_total_if_added_paise'] for row in rows],[35500,37000])
        self.assertTrue(all(row['status']=='VERIFIED' for row in rows))

class PreferenceApplicationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self): PreferencesTest.setUp(self)
    def tearDown(self): PreferencesTest.tearDown(self)
    async def test_account_only_preference_routes_and_context(self):
        from unittest.mock import patch
        from fastapi import HTTPException
        from starlette.requests import Request
        from backend import genie
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/preferences','query_string':b'','headers':[]})
        import asyncio
        owner={'uid':1,'expires_at':9999999999,'lock':asyncio.Lock()}; other={'uid':2,'expires_at':9999999999,'lock':asyncio.Lock()}
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value=owner):
            saved=await genie.save_preferences({'expected_revision':0,'enabled':True,'preferred_spice':2},request,'1','owner')
            self.assertEqual(saved['revision'],1)
            self.assertEqual((await genie.get_preferences('owner'))['preferred_spice'],2)
            context=await genie.customer_context(genie.ContextRequest(timezone_name='Asia/Kolkata'),request,'1','owner')
            self.assertEqual(context['authorization'],'NOT_GRANTED')
            self.assertEqual(context['weather']['status'],'NOT_ENABLED')
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value=other):
            self.assertEqual((await genie.get_preferences('other'))['revision'],0)
            with self.assertRaises(HTTPException):await genie.delete_preferences(genie.ResumeRequest(expected_revision=1),request,'1','other')
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value={'uid':1}):
            with self.assertRaises(HTTPException):await genie.get_preferences('guest')
