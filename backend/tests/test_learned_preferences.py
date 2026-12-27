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
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=400)
        self.assertEqual(result['order_count'],2);self.assertEqual(result['frequent_dishes'],[{'dish_id':'ck-103','order_count':2}])
        with closing(connect(self.db)) as db:self.assertFalse(learn.infer_in_transaction(db,2,now=400)['settings']['enabled'])
        learn.change(self.db,1,1,False,now=410)
        with closing(connect(self.db)) as db:self.assertEqual(learn.infer_in_transaction(db,1,now=420)['order_count'],0)
        learn.change(self.db,1,2,True,now=430)
        with closing(connect(self.db)) as db:self.assertEqual(learn.infer_in_transaction(db,1,now=440)['order_count'],0)
        with self.assertRaises(learn.Conflict):learn.change(self.db,1,2,True,now=440)
        with closing(connect(self.db)) as db:self.assertEqual(learn.infer_in_transaction(db,1,now=learn.WINDOW+1000)['order_count'],0)
    def test_historical_cuisine_spice_and_budget_are_bounded_and_consent_gated(self):
        learn.change(self.db,1,0,True,now=100)
        self.order(1,'h1','ck-103',110,total=15000,cuisine='South Indian',spice=2)
        self.order(1,'h2','ck-105',120,total=21000,cuisine='South Indian',spice=2)
        self.order(1,'h3','ck-100',125,cancelled=126,total=10000,cuisine='Other',spice=4)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=400)
        self.assertEqual(result['frequent_cuisines'],[{'cuisine':'south indian','order_count':2}])
        self.assertEqual(result['preferred_spice'],2)
        self.assertEqual(result['median_food_subtotal_paise'],18000)
        learn.change(self.db,1,1,False,now=410)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=420)
        self.assertEqual((result['frequent_cuisines'],result['preferred_spice'],result['median_food_subtotal_paise']),([],None,None))

    def test_even_history_median_changes_verified_recommendation_order(self):
        import time
        now=time.time();learn.change(self.db,1,0,True,now=now-400)
        self.order(1,'budget-a','ck-103',now-300,total=15000)
        self.order(1,'budget-b','ck-105',now-290,total=21000)
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-103','ck-105')]}]}
        session={'uid':1};ref=assurance.issue(self.db,session,results,now=now)
        request={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        ranked=assurance.verify(self.db,session,request,now=now+1)['candidates']
        self.assertEqual(ranked[0]['candidate_id'],'ck-105')
        self.assertIn('historical median',ranked[0]['ranking_reason'])
        self.assertTrue(all(row['status']=='VERIFIED' for row in ranked))
        learn.change(self.db,1,1,False,now=now+2)
        withdrawn=assurance.verify(self.db,session,request,now=now+3)['candidates']
        self.assertEqual(withdrawn[0]['candidate_id'],'ck-103')

    def test_conflicting_spice_evidence_remains_unknown(self):
        learn.change(self.db,1,0,True,now=100)
        for i,spice in enumerate((2,2,4,4)):
            self.order(1,'tie'+str(i),'ck-103',110+i,spice=spice)
        with closing(connect(self.db)) as db: result=learn.infer_in_transaction(db,1,now=400)
        self.assertIsNone(result['preferred_spice'])

    def test_in_progress_orders_are_not_learning_evidence(self):
        from backend import commerce
        delivery_delay=(len(commerce.STATES)-1)*commerce.STEP_SECONDS
        learn.change(self.db,1,0,True,now=100)
        self.order(1,'not-delivered','ck-105',200)
        with closing(connect(self.db)) as db:
            self.assertEqual(learn.infer_in_transaction(db,1,now=200+delivery_delay-1)['order_count'],0)
            self.assertEqual(learn.infer_in_transaction(db,1,now=200+delivery_delay)['order_count'],1)
        self.order(1,'cancelled-before-delivery','ck-105',210,cancelled=211)
        self.order(1,'invalid-snapshot','',201,total=100)
        with closing(connect(self.db)) as db:
            result=learn.infer_in_transaction(db,1,now=210+delivery_delay+1)
        self.assertEqual(result['order_count'],1)
        self.assertIsNone(result['median_food_subtotal_paise'])
        self.assertEqual(result['source'],'owner_completed_simulated_orders')

    def test_different_owners_histories_reset_and_new_restriction_change_rankings(self):
        import time
        now=time.time()
        with connect(self.db) as db:
            db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(3,'nonveg','[]','Mysuru',500)")
        for uid in (1,3):learn.change(self.db,uid,0,True,now=now-400)
        self.order(1,'first-a','ck-103',now-300);self.order(1,'first-b','ck-103',now-290)
        self.order(3,'second-a','ck-105',now-300);self.order(3,'second-b','ck-105',now-290)
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
        sessions=[{'uid':1},{'uid':3}]; requests=[]
        for session in sessions:
            ref=assurance.issue(self.db,session,results,now=now)
            requests.append({'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']})
        first=assurance.verify(self.db,sessions[0],requests[0],now=now+1)['candidates']
        second=assurance.verify(self.db,sessions[1],requests[1],now=now+1)['candidates']
        self.assertEqual(first[0]['candidate_id'],'ck-103')
        self.assertEqual(second[0]['candidate_id'],'ck-105')
        self.assertTrue(all(row['status']=='VERIFIED' for row in first+second))
        learn.change(self.db,1,1,True,now=now+2)
        reset=assurance.verify(self.db,sessions[0],requests[0],now=now+3)['candidates']
        self.assertEqual(reset[0]['candidate_id'],'ck-100')
        with connect(self.db) as db:db.execute("UPDATE users SET diet='jain' WHERE id=3")
        ref=assurance.issue(self.db,sessions[1],results,now=now+4)
        restricted=assurance.verify(self.db,sessions[1],{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=now+5)['candidates']
        self.assertEqual(restricted[0]['candidate_id'],'ck-103')
        self.assertEqual(next(row for row in restricted if row['candidate_id']=='ck-105')['status'],'REJECTED')

    def test_recorded_spice_tendency_ranks_eligible_candidates_without_repeated_dish(self):
        import time
        now=time.time();learn.change(self.db,1,0,True,now=now-400)
        self.order(1,'spice1','ck-103',now-300,cuisine='South Indian',spice=2)
        self.order(1,'spice2','ck-105',now-290,cuisine='South Indian',spice=2)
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
        now=time.time();learn.change(self.db,1,0,True,now=now-400)
        self.order(1,'a','ck-103',now-300);self.order(1,'b','ck-103',now-290)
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

    def test_explanations_reflect_only_currently_enabled_matching_signals(self):
        import time
        from backend import customer_preferences
        now=time.time();learn.change(self.db,1,0,True,now=now-400)
        self.order(1,'history-a','ck-103',now-300)
        self.order(1,'history-b','ck-103',now-290)
        customer_preferences.save(self.db,1,{'expected_revision':0,'enabled':True,'favorite_dish_ids':['ck-105']})
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
        session={'uid':1};ref=assurance.issue(self.db,session,results,now=now)
        request={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        rows={row['candidate_id']:row for row in assurance.verify(self.db,session,request,now=now+1)['candidates']}
        self.assertIn('saved as a favorite',rows['ck-105']['ranking_reason'])
        self.assertNotIn('favorite',rows['ck-103']['ranking_reason'])
        self.assertIn('repeatedly',rows['ck-103']['ranking_reason'])
        self.assertNotIn('repeatedly',rows['ck-100']['ranking_reason'])
        learn.change(self.db,1,1,False,now=now+2)
        customer_preferences.delete(self.db,1,1)
        rows=assurance.verify(self.db,session,request,now=now+3)['candidates']
        self.assertTrue(all('favorite' not in row['ranking_reason'] and 'history' not in row['ranking_reason'] for row in rows))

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
