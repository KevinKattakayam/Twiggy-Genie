"""Independent synthetic review, repair and transactional preservation tests."""
import json
import asyncio
from unittest.mock import patch
from starlette.requests import Request
from collections import Counter
from itertools import product
import sqlite3
from pathlib import Path
import tempfile
import unittest
from backend import commerce,genie,meal_intent,proposals
from backend.catalog import mapped_records,validate_canonical
from backend.dev_api import connect
from tools.import_catalog import _database

FIXTURE=Path(__file__).resolve().parents[2]/'data/fixtures/independent_catalog'
class BudgetReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.db=str(Path(self.temp.name)/'state.sqlite3')
        raw={name:json.loads((FIXTURE/(name+'.json')).read_text()) for name in ('restaurants','dishes')}
        mapping=json.loads((FIXTURE/'mapping.json').read_text())
        catalog=validate_canonical(mapped_records(raw,mapping),source='independent-synthetic-v1',availability_policy='strict')[0]
        _database(self.db,catalog,'independent-synthetic-v1','synthetic')
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','["peanut"]','Mysuru',500),(2,'veg','[]','Mysuru',500)])
            commerce.settings(db,1)
            db.executemany('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(1,?,1)',[('ck-100',),('ck-103',)])
            self.catalog=commerce.catalog(db)
        self.change={'expected_cart_version':0,'budget_paise':35500,'per_item_budget_paise':18000,'clear_per_item_budget':False}
    def review(self):return proposals.create(self.db,1,'budget_reconciliation',budget_change=self.change,now=101)
    def test_approved_budget_preserves_cart_then_reviewed_repair(self):
        old=commerce.preview(self.db,1,self.catalog,now=100)
        review=self.review();self.assertEqual(review['status'],'RECONCILIATION_REQUIRED')
        entry=review['proposals'][0]; impact=entry['review']['requirement_impact']
        self.assertEqual(impact['outcome'],'RECONCILIATION_REQUIRED')
        self.assertEqual(impact['replacement_search'],'NOT_SEARCHED')
        self.assertEqual(impact['lock_status'],'NOT_EVALUATED')
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1})
            self.assertIsNone(commerce.settings(db,1)['budget_paise'])
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,2,entry['proposal_id'],now=102)
        applied=proposals.apply(self.db,1,entry['proposal_id'],now=102)
        self.assertFalse(applied['checkout_ready'])
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1})
            self.assertEqual(commerce.profile(db,1)['allergens'],['peanut'])
        with self.assertRaises(commerce.Rejected):commerce.place(self.db,1,self.catalog,old['confirmation_id'],now=103)
        with self.assertRaises(commerce.Rejected):commerce.preview(self.db,1,self.catalog,now=103)
        repair=proposals.create(self.db,1,'repair',slots=[['ck-103','ck-105'],['ck-100','ck-105']],expected_cart_version=1,now=104)
        self.assertEqual(repair['status'],'FEASIBLE');candidate=repair['proposals'][0]
        self.assertEqual(candidate['review']['verification']['status'],'VERIFIED')
        self.assertEqual(candidate['review']['items'],{'ck-100':1,'ck-105':1})
        self.assertTrue(candidate['review']['search_complete'])
        # Independently enumerate the supplied two-slot fixture, without the
        # production planner or verifier, and check the preservation objective.
        facts={d['id']:d for r in self.catalog for d in r['dishes']}
        original={'ck-100':1,'ck-103':1}; feasible=[]
        for assignment in product(['ck-103','ck-105'],['ck-100','ck-105']):
            basket=dict(Counter(assignment)); dishes=[facts[key] for key in basket]
            subtotal=sum(facts[key]['price_paise']*qty for key,qty in basket.items())
            if (subtotal<=35500 and all(d['price_paise']<=18000 and d['kind']=='veg'
                    and d['available'] is True and d['allergens']==[] for d in dishes)):
                retained=sum(min(qty,basket.get(key,0)) for key,qty in original.items())
                feasible.append((retained,subtotal,basket))
        self.assertEqual(len(feasible),2)
        cheapest=min(feasible,key=lambda x:x[1]);best=max(x[0] for x in feasible)
        chosen=candidate['review']['items']; retained=sum(min(q,chosen.get(k,0)) for k,q in original.items())
        self.assertEqual((retained,best,cheapest[0],cheapest[1]),(1,1,0,35000))
        with connect(self.db) as db:self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1})
        proposals.apply(self.db,1,candidate['proposal_id'],now=105)
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,candidate['proposal_id'],now=106)
        preview=commerce.preview(self.db,1,self.catalog,now=107)
        order=commerce.place(self.db,1,self.catalog,preview['confirmation_id'],now=108)
        retry=commerce.place(self.db,1,self.catalog,preview['confirmation_id'],now=109)
        self.assertEqual(order['order_id'],retry['order_id'])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=1').fetchone()[0],1)
    def test_authenticated_budget_review_endpoint_preserves_state_until_approval(self):
        async def scenario():
            session={'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
            request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/budget-reconciliation/review','query_string':b'','headers':[]})
            body=genie.BudgetChange(**self.change)
            with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=session):
                result=await genie.review_budget_reconciliation(body,request,'1','synthetic-session')
                self.assertEqual(result['status'],'RECONCILIATION_REQUIRED')
                self.assertIn(result['proposals'][0]['proposal_id'],session['proposal_ids'])
                with connect(self.db) as db:
                    self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1})
                    self.assertIsNone(commerce.settings(db,1)['budget_paise'])
        asyncio.run(scenario())

    def test_stale_budget_review_and_atomic_rollback(self):
        entry=self.review()['proposals'][0]
        with connect(self.db) as db:
            db.execute("CREATE TRIGGER inject_budget_failure BEFORE UPDATE OF budget_paise ON cart_settings BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):proposals.apply(self.db,1,entry['proposal_id'],now=102)
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1});self.assertIsNone(commerce.settings(db,1)['budget_paise'])
            db.execute('DROP TRIGGER inject_budget_failure')
            db.execute('UPDATE cart_settings SET version=version+1 WHERE user_id=1')
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,entry['proposal_id'],now=103)
    def test_unknown_independent_cart_check_cannot_be_presented_as_ready(self):
        unchanged={'expected_cart_version':0,'budget_paise':50000,'per_item_budget_paise':None,'clear_per_item_budget':False}
        unknown={'status':'UNKNOWN','reasons':['synthetic_missing_fact'],'subtotal_paise':None,'fees_and_taxes':'not modelled'}
        with patch.object(proposals.allocation_verifier,'verify',return_value=unknown):
            with self.assertRaises(commerce.Rejected):
                proposals.create(self.db,1,'budget_reconciliation',budget_change=unchanged,now=101)
        with connect(self.db) as db:
            self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1})
            self.assertIsNone(commerce.settings(db,1)['budget_paise'])

    def test_meal_locks_and_revision_fence_ordinary_repair(self):
        with connect(self.db) as db:
            meal_intent.setup(db)
            db.execute('INSERT INTO meal_intents(user_id,revision,state) VALUES(?,?,?)',(1,1,json.dumps({'slots':[{'id':'x','locked':True}]})))
        with self.assertRaises(commerce.Rejected):proposals.create(self.db,1,'repair',slots=[['ck-100'],['ck-103']],now=101)
        with connect(self.db) as db:db.execute('UPDATE meal_intents SET revision=2,state=? WHERE user_id=1',(json.dumps({'slots':[{'id':'x','locked':False}]}),))
        review=proposals.create(self.db,1,'repair',slots=[['ck-100'],['ck-103']],now=102)
        with connect(self.db) as db:db.execute('UPDATE meal_intents SET revision=3,state=? WHERE user_id=1',(json.dumps({'slots':[{'id':'x','locked':True}]}),))
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,review['proposals'][0]['proposal_id'],now=103)
        with connect(self.db) as db:self.assertEqual(commerce.rows(db,1),{'ck-100':1,'ck-103':1})
if __name__=='__main__':unittest.main()
