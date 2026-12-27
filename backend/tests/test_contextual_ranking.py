from datetime import datetime, timedelta, timezone
import unittest
from backend import contextual_intelligence as context, contextual_ranking as ranking

class ContextRankingTest(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_context_tracks_meal_boundary_without_losing_rain_rule(self):
        now=datetime(2026,1,2,14,59,tzinfo=timezone.utc)
        data=await context.describe_context(timezone_name='UTC',now=now)
        data['weather']={'status':'FRESH','usable_for_context':True,'valid_at':now.isoformat(),
                         'precipitation_mm':0.5,'weather_code':61}
        rules=[{'trigger':'lunch','cuisine':'Coastal'}, {'trigger':'afternoon','cuisine':'Thai'},
               {'trigger':'rain','cuisine':'Noodles'}]
        self.assertEqual([rule['trigger'] for rule in ranking.active_rules(data,rules,now=now.timestamp())],
                         ['lunch','rain'])
        later=(now+timedelta(minutes=2)).timestamp()
        self.assertEqual([rule['trigger'] for rule in ranking.active_rules(data,rules,now=later)],
                         ['afternoon','rain'])

    async def test_explicit_time_and_rain_freshness(self):
        now=datetime(2026,1,2,13,tzinfo=timezone.utc)
        data=await context.describe_context(timezone_name='UTC',now=now)
        rules=[{'trigger':'lunch','cuisine':'Coastal'}]
        self.assertEqual(ranking.active_rules(data,rules,now=now.timestamp()),[{'trigger':'lunch','cuisine':'coastal'}])
        self.assertEqual(ranking.active_rules(data,rules,now=now.timestamp()+901),[])
        self.assertEqual(ranking.active_rules(data,[{'trigger':'rain','cuisine':'Coastal'}],now=now.timestamp()),[])
        data['weather']={'status':'FRESH','usable_for_context':True,'valid_at':now.isoformat(),'precipitation_mm':0.2,'weather_code':61}
        self.assertEqual(len(ranking.active_rules(data,[{'trigger':'rain','cuisine':'Coastal'}],now=now.timestamp())),1)
        data['weather']['weather_code']=0
        self.assertEqual(ranking.active_rules(data,[{'trigger':'rain','cuisine':'Coastal'}],now=now.timestamp()),[])
        data['weather']['weather_code']=61
        data['weather']['status']='STALE'
        self.assertEqual(ranking.active_rules(data,[{'trigger':'rain','cuisine':'Coastal'}],now=now.timestamp()),[])

    async def test_accepted_provider_clock_skew_is_consistent_with_ranking(self):
        now=datetime(2026,1,2,13,tzinfo=timezone.utc)
        data=await context.describe_context(timezone_name='UTC',now=now)
        data['weather']={'status':'FRESH','usable_for_context':True,
            'valid_at':(now+timedelta(seconds=context.MAX_FUTURE_SKEW_SECONDS)).isoformat(),
            'precipitation_mm':0.5,'weather_code':61}
        rules=[{'trigger':'rain','cuisine':'Coastal'}]
        self.assertEqual(len(ranking.active_rules(data,rules,now=now.timestamp())),1)
        data['weather']['valid_at']=(now+timedelta(seconds=context.MAX_FUTURE_SKEW_SECONDS+1)).isoformat()
        self.assertEqual(ranking.active_rules(data,rules,now=now.timestamp()),[])
    async def test_invalid_and_conflicting_context_falls_back(self):
        now=datetime(2026,1,2,13,tzinfo=timezone.utc);data=await context.describe_context(timezone_name='UTC',now=now)
        self.assertEqual(ranking.active_rules(data,[{'trigger':'lunch','cuisine':'Coastal','unexpected':'x'}],now=now.timestamp()),[])
        data['meal_period']='dinner'
        self.assertEqual(ranking.active_rules(data,[{'trigger':'lunch','cuisine':'Coastal'}],now=now.timestamp()),[])
        self.assertEqual(ranking.active_rules(None,[],now=now.timestamp()),[])

class ContextRecommendationTest(unittest.TestCase):
    def setUp(self):
        from backend.tests import test_customer_preferences as fixture
        fixture.PreferencesTest.setUp(self)
        from backend.dev_api import connect
        import json,copy
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            restaurant=copy.deepcopy(next(r for r in catalog if r['id']=='v-21'))
            restaurant.update(id='synthetic-venue-24',name='Synthetic Noodle Venue',cuisine='Noodles')
            dish=next(d for d in restaurant['dishes'] if d['id']=='ck-103')
            dish.update(id='synthetic-dish-24',restaurant_id='synthetic-venue-24')
            restaurant['dishes']=[dish];catalog.append(restaurant)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
    def tearDown(self):self.temp.cleanup()
    def test_context_cannot_promote_rejected_dish(self):
        from backend import recommendation_assurance as assurance
        import time
        now=time.time();local=datetime.fromtimestamp(now,timezone.utc)
        session={'uid':2,'context_ranking_context':{'local_time':local.isoformat(),'timezone':'UTC','meal_period':context._meal_period(local.hour),'weather':{'status':'NOT_ENABLED'}},
                 'context_ranking_rules':[{'trigger':context._meal_period(local.hour),'cuisine':'South Indian'}]}
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-100'}]},
                 {'id':'synthetic-venue-24','matching_dishes':[{'id':'synthetic-dish-24'}]}]}
        ref=assurance.issue(self.db,session,results,now=now)
        rows=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=now+1)['candidates']
        self.assertEqual(rows[0]['status'],'VERIFIED')
        self.assertEqual(next(row for row in rows if row['candidate_id']=='ck-100')['status'],'REJECTED')

    def test_context_reorders_only_verified_and_expires(self):
        from backend import recommendation_assurance as assurance
        import time
        now=time.time();local=datetime.fromtimestamp(now,timezone.utc)
        session={'uid':1};results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-103'}]},
                    {'id':'synthetic-venue-24','matching_dishes':[{'id':'synthetic-dish-24'}]}]}
        ref=assurance.issue(self.db,session,results,now=now);proposal={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        initial=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        session['context_ranking_context']={'local_time':local.isoformat(),'timezone':'UTC','meal_period':context._meal_period(local.hour),'weather':{'status':'NOT_ENABLED'}}
        session['context_ranking_rules']=[{'trigger':context._meal_period(local.hour),'cuisine':'Noodles'}]
        ranked=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        self.assertEqual(ranked[0]['candidate_id'],'synthetic-dish-24')
        self.assertEqual({x['candidate_id']:x['status'] for x in initial},{x['candidate_id']:x['status'] for x in ranked})
        session['context_ranking_context']['local_time']=datetime.fromtimestamp(now-901,timezone.utc).isoformat()
        expired=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        self.assertEqual([x['candidate_id'] for x in initial],[x['candidate_id'] for x in expired])

    def test_context_cuisine_matches_equivalent_unicode_after_policy_checks(self):
        from backend import recommendation_assurance as assurance
        from backend.dev_api import connect
        import json,time
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(r for r in catalog if r['id']=='synthetic-venue-24')['cuisine']='Café cuisine'
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,ensure_ascii=False),))
        now=time.time();local=datetime.fromtimestamp(now,timezone.utc)
        session={'uid':1,'context_ranking_context':{'local_time':local.isoformat(),'timezone':'UTC',
            'meal_period':context._meal_period(local.hour),'weather':{'status':'NOT_ENABLED'}},
            'context_ranking_rules':[{'trigger':context._meal_period(local.hour),'cuisine':'Cafe\u0301 cuisine'}]}
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-103'}]},
                 {'id':'synthetic-venue-24','matching_dishes':[{'id':'synthetic-dish-24'}]}]}
        ref=assurance.issue(self.db,session,results,now=now)
        rows=assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=now+1)['candidates']
        self.assertEqual(rows[0]['candidate_id'],'synthetic-dish-24')
        self.assertEqual(rows[0]['status'],'VERIFIED')
        self.assertIn('cuisine preference',rows[0]['ranking_reason'])

    def test_rain_changes_ranking_only_when_fresh_and_saved_preference_wins(self):
        from backend import recommendation_assurance as assurance, customer_preferences
        import time
        now=time.time();local=datetime.fromtimestamp(now,timezone.utc)
        session={'uid':1};results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-103'}]},
                 {'id':'synthetic-venue-24','matching_dishes':[{'id':'synthetic-dish-24'}]}]}
        ref=assurance.issue(self.db,session,results,now=now)
        proposal={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']}
        baseline=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        session['context_ranking_context']={'local_time':local.isoformat(),'timezone':'UTC',
            'meal_period':context._meal_period(local.hour),'weather':{'status':'FRESH','usable_for_context':True,
            'valid_at':local.isoformat(),'precipitation_mm':0.3,'weather_code':61}}
        session['context_ranking_rules']=[{'trigger':'rain','cuisine':'Noodles'}]
        rainy=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        self.assertEqual(rainy[0]['candidate_id'],'synthetic-dish-24')
        self.assertIn('provider-reported rain',rainy[0]['ranking_reason'])
        self.assertEqual({x['candidate_id']:x['status'] for x in baseline},
                         {x['candidate_id']:x['status'] for x in rainy})
        customer_preferences.save(self.db,1,{'expected_revision':0,'enabled':True,'cuisines':['South Indian']})
        preferred=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        self.assertEqual(preferred[0]['candidate_id'],'ck-103')
        customer_preferences.delete(self.db,1,1)
        session['context_ranking_context']['weather']['status']='STALE'
        stale=assurance.verify(self.db,session,proposal,now=now+1)['candidates']
        self.assertEqual([x['candidate_id'] for x in baseline],[x['candidate_id'] for x in stale])

class ContextApplicationTest(unittest.IsolatedAsyncioTestCase):
    async def test_customer_rule_consent_and_withdrawal(self):
        import asyncio
        from unittest.mock import patch
        from starlette.requests import Request
        from backend import genie
        session={'uid':1,'lock':asyncio.Lock()}
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/context','query_string':b'','headers':[]})
        trigger=context._meal_period(datetime.now(timezone.utc).hour)
        with patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'session_for',return_value=session):
            result=await genie.customer_context(genie.ContextRequest(timezone_name='UTC',ranking_rules=[{'trigger':trigger,'cuisine':'Noodles'}]),request,'1','owner')
            self.assertEqual(result['ranking_rule_count'],1)
            self.assertTrue(ranking.active_rules(session['context_ranking_context'],session['context_ranking_rules']))
            await genie.customer_context(genie.ContextRequest(timezone_name='UTC'),request,'1','owner')
            self.assertNotIn('context_ranking_rules',session)
