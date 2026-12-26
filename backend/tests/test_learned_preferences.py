"""Independent consent, isolation, reset, aging and ranking checks."""
import json
import unittest
from contextlib import closing
from backend import learned_preferences as learn, recommendation_assurance as assurance
from backend.dev_api import connect
from backend.tests import test_customer_preferences as fixture

class LearnedPreferencesTest(unittest.TestCase):
    def setUp(self): fixture.PreferencesTest.setUp(self)
    def tearDown(self): fixture.PreferencesTest.tearDown(self)
    def order(self,uid,ident,dish,stamp,cancelled=None,total=19000,cuisine=None,spice=None):
        snapshot=json.dumps({'items':[{'dish_id':dish,'restaurant_cuisine':cuisine,'spice_level':spice}], 'total_paise':total})
        with connect(self.db) as db:
            db.execute('INSERT INTO confirmations VALUES(?,?,?,?,?)',(ident,uid,snapshot,stamp+100,1))
            db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at,cancelled_at) VALUES(?,?,?,?,?,?)',(ident,uid,ident,snapshot,stamp,cancelled))
    def test_consent_isolation_aging_withdraw_and_reset(self):
        self.order(1,'old','ck-100',90);self.order(2,'other','ck-105',110)
        learn.change(self.db,1,0,True,now=100)
        self.order(1,'one','ck-103',110);self.order(1,'two','ck-103',120)
        self.order(1,'cancelled','ck-100',125,cancelled=126)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=130)
        self.assertEqual(result['order_count'],2);self.assertEqual(result['frequent_dishes'],[{'dish_id':'ck-103','order_count':2}])
        with closing(connect(self.db)) as db:self.assertFalse(learn.infer_in_transaction(db,2,now=130)['settings']['enabled'])
        learn.change(self.db,1,1,False,now=140)
        with closing(connect(self.db)) as db:self.assertEqual(learn.infer_in_transaction(db,1,now=150)['order_count'],0)
        learn.change(self.db,1,2,True,now=150)
        with closing(connect(self.db)) as db:self.assertEqual(learn.infer_in_transaction(db,1,now=160)['order_count'],0)
        with self.assertRaises(learn.Conflict):learn.change(self.db,1,2,True,now=160)
        with closing(connect(self.db)) as db:self.assertEqual(learn.infer_in_transaction(db,1,now=learn.WINDOW+1000)['order_count'],0)
    def test_historical_cuisine_spice_and_budget_are_bounded_and_consent_gated(self):
        learn.change(self.db,1,0,True,now=100)
        self.order(1,'h1','ck-103',110,total=15000,cuisine='South Indian',spice=2)
        self.order(1,'h2','ck-105',120,total=21000,cuisine='South Indian',spice=2)
        self.order(1,'h3','ck-100',125,cancelled=126,total=10000,cuisine='Other',spice=4)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=130)
        self.assertEqual(result['frequent_cuisines'],[{'cuisine':'south indian','order_count':2}])
        self.assertEqual(result['preferred_spice'],2)
        self.assertEqual(result['median_food_subtotal_paise'],15000)
        learn.change(self.db,1,1,False,now=140)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=150)
        self.assertEqual((result['frequent_cuisines'],result['preferred_spice'],result['median_food_subtotal_paise']),([],None,None))

    def test_conflicting_spice_evidence_remains_unknown(self):
        learn.change(self.db,1,0,True,now=100)
        for i,spice in enumerate((2,2,4,4)):
            self.order(1,'tie'+str(i),'ck-103',110+i,spice=spice)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=130)
        self.assertIsNone(result['preferred_spice'])

    def test_recorded_spice_tendency_ranks_eligible_candidates_without_repeated_dish(self):
        import time
        now=time.time();learn.change(self.db,1,0,True,now=now-50)
        self.order(1,'spice1','ck-103',now-30,cuisine='South Indian',spice=2)
        self.order(1,'spice2','ck-105',now-20,cuisine='South Indian',spice=2)
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
        session={'uid':1};ref=assurance.issue(self.db,session,results,now=now)
        req={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        rows=assurance.verify(self.db,session,req,now=now+1)['candidates']
        self.assertEqual(rows[0]['spice_level'],2)
        self.assertTrue(all(row['status']=='VERIFIED' for row in rows))
        from backend import customer_preferences
        customer_preferences.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_spice':4})
        rows=assurance.verify(self.db,session,req,now=now+1)['candidates']
        self.assertEqual(rows[0]['spice_level'],4)

    def test_learned_order_never_overrides_eligibility_or_explicit_preference(self):
        import time
        now=time.time();learn.change(self.db,1,0,True,now=now-50)
        self.order(1,'a','ck-103',now-30);self.order(1,'b','ck-103',now-20)
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
        session={'uid':1};ref=assurance.issue(self.db,session,results,now=now)
        req={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        baseline=assurance.verify(self.db,session,req,now=now+1)['candidates']
        self.assertEqual(baseline[0]['candidate_id'],'ck-103')
        from backend import customer_preferences
        customer_preferences.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_spice':4})
        rows=assurance.verify(self.db,session,req,now=now+1)['candidates']
        self.assertEqual(rows[0]['spice_level'],4)
        self.assertEqual({x['candidate_id']:x['status'] for x in rows},{x['candidate_id']:x['status'] for x in baseline})

class LearnedApplicationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):fixture.PreferencesTest.setUp(self)
    def tearDown(self):fixture.PreferencesTest.tearDown(self)
    async def test_authenticated_consent_and_withdrawal(self):
        from unittest.mock import patch
        from fastapi import HTTPException
        from starlette.requests import Request
        from backend import genie
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/preferences/learning','query_string':b'','headers':[]})
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value={'uid':1,'expires_at':9999999999}):
            self.assertFalse((await genie.get_learning('owner'))['settings']['enabled'])
            self.assertTrue((await genie.set_learning(genie.LearningRequest(expected_revision=0,enabled=True),request,'1','owner'))['enabled'])
            self.assertFalse((await genie.set_learning(genie.LearningRequest(expected_revision=1,enabled=False),request,'1','owner'))['enabled'])
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value={'uid':1}):
            with self.assertRaises(HTTPException):await genie.get_learning('guest')
