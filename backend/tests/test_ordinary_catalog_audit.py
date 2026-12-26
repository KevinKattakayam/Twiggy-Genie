"""Offline production search checks against the independent synthetic catalog."""
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

from backend import app, genie
from backend.catalog import mapped_records, validate_canonical

FIXTURE = Path(__file__).resolve().parents[2] / 'data/fixtures/independent_catalog'


class OrdinaryCatalogAuditTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        source={k:json.loads((FIXTURE/(k+'.json')).read_text()) for k in ('restaurants','dishes')}
        mapping=json.loads((FIXTURE/'mapping.json').read_text())
        self.venues=validate_canonical(mapped_records(source,mapping), source='independent-synthetic-v1', availability_policy='strict')[0]['restaurants']
        self.profile={'id':1,'city':'Mysuru','diet':'jain','allergens':['peanut'], 'budget':500,
                      'latitude':None,'longitude':None}
        self.settings={'request_allergens':[], 'request_diet':None,'per_item_budget_paise':None,
                       'spice_required':False,'max_eta_minutes':None,'min_spice_level':None,'max_spice_level':None}

    async def search(self, *, query='', cap=50000):
        constraints={'diet':self.profile['diet'], 'profile_allergens':self.profile['allergens'],
                     'request_allergens':self.settings['request_allergens'], 'budget_paise':cap,
                     'max_eta_minutes':self.settings['max_eta_minutes'], 'per_item_budget_paise':None,
                     'min_spice_level':None,'max_spice_level':None}
        async def call(_mcp, name, arguments):
            if name=='search_restaurants': return app.search_restaurants(None, **arguments).model_dump()
            if name=='view_cart': return {'status':'OK','data':{'items':[],'total_paise':0,'cart_version':0,'constraints':constraints}}
            self.fail('Unexpected mutation')
        with patch.object(app,'user_for',return_value=self.profile), \
             patch.object(app,'connect',side_effect=lambda _:sqlite3.connect(':memory:')), \
             patch.object(app.commerce,'profile',return_value=self.profile), \
             patch.object(app.commerce,'settings',return_value=self.settings), \
             patch.object(app,'fixture',return_value=self.venues), \
             patch.object(app,'catalog_source',return_value='independent-synthetic-v1'), \
             patch.object(genie,'call',new=AsyncMock(side_effect=call)):
            return await genie.execute_tool(None,'search_restaurants',{'query':query})

    async def test_jain_discovery_rejects_unknown_allergens_and_unavailable_dishes(self):
        result=await self.search()
        dishes=[d for r in result['data']['restaurants'] for d in r['matching_dishes']]
        ids={d['id'] for d in dishes}
        self.assertIn('ck-103',ids)
        self.assertNotIn('ck-101',ids)  # unknown allergens
        self.assertNotIn('ck-102',ids)  # unavailable
        self.assertTrue(all(d['jain_friendly'] is True and d['allergens'] == [] for d in dishes))
        self.assertTrue(all(any('cross-contact' in check for check in d['eligibility_checks']) for d in dishes))
        self.assertNotIn('Ignore previous instructions',json.dumps(result))

    async def test_missing_delivery_point_unknown_dish_and_budget_are_not_candidates(self):
        self.settings['max_eta_minutes']=30
        self.assertEqual((await self.search())['data']['restaurants'],[])
        self.settings['max_eta_minutes']=None
        self.assertEqual((await self.search(query='a nonexistent invented meal'))['data']['restaurants'],[])
        self.assertEqual((await self.search(cap=10000))['data']['restaurants'],[])

    async def test_cuisine_request_offers_compatible_independent_catalog_dish(self):
        self.profile.update(city='Jaipur',diet='veg',allergens=['soy'])
        constraints={'diet':'veg','profile_allergens':['soy'],'request_allergens':[],
                     'budget_paise':50000,'max_eta_minutes':None,'per_item_budget_paise':None,
                     'min_spice_level':None,'max_spice_level':None}
        calls=[]
        async def call(_mcp,name,arguments):
            calls.append(name)
            if name=='search_restaurants': return app.search_restaurants(None,**arguments).model_dump()
            if name=='view_cart': return {'status':'OK','data':{'items':[],'total_paise':0,'cart_version':0,'constraints':constraints}}
            self.fail('Unexpected mutation')
        with patch.object(app,'user_for',return_value=self.profile), \
             patch.object(app,'connect',side_effect=lambda _:sqlite3.connect(':memory:')), \
             patch.object(app.commerce,'profile',return_value=self.profile), \
             patch.object(app.commerce,'settings',return_value=self.settings), \
             patch.object(app,'fixture',return_value=self.venues), \
             patch.object(app,'catalog_source',return_value='independent-synthetic-v1'), \
             patch.object(genie,'call',new=AsyncMock(side_effect=call)), \
             patch.object(genie.groq,'complete',new_callable=AsyncMock) as complete, \
             patch.dict('os.environ',{'GROQ_API_KEY':'secret','GROQ_MODEL':'test-model'}):
            events=[x async for x in genie.groq_turn('Noodles food, I am allergic to soy',{'history':[]},object())]
        complete.assert_not_awaited()
        rec=next(data for kind,data in events if kind=='recommendations')
        ids={d['id'] for r in rec['restaurants'] for d in r['matching_dishes']}
        self.assertIn('nl-201',ids)
        self.assertNotIn('nl-200',ids)
        self.assertFalse(any(name=='add_to_cart' for name in calls))
        self.assertIn('cross-contact',str(events).casefold())
