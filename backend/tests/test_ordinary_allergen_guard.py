import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import httpx

from backend import diagnostics, genie

PROFILE = {'city':'Mysuru', 'diet':'veg', 'allergens':['soy'], 'budget':500}
SETTINGS = {'request_allergens':[], 'request_diet':None, 'budget_paise':None,
            'per_item_budget_paise':None, 'max_eta_minutes':None,
            'min_spice_level':None, 'max_spice_level':None, 'spice_required':False}

def listing(allergens, name='Chili Tofu Noodles'):
    return {'name':name, 'kind':'veg', 'allergens':allergens, 'jain_friendly':False, 'available':True}

def venue(*dishes):
    return [{'city':'Mysuru', 'open':True, 'dishes':list(dishes)}]

class OrdinaryAllergenGuardTest(unittest.IsolatedAsyncioTestCase):
    def test_parenthesized_catalog_variants_are_checked_as_a_group(self):
        f=genie.explicit_allergen_issue
        request='I want garden lentil bowl'
        conflict=listing(['soy'],name='Garden Lentil Bowl (Regular)')
        compatible=listing([],name='Garden Lentil Bowl (Special)')
        unknown=listing(None,name='Garden Lentil Bowl (Large)')
        self.assertEqual(f(request,PROFILE,SETTINGS,venue(conflict))[0],'conflict')
        self.assertEqual(f(request,PROFILE,SETTINGS,venue(conflict,compatible))[0],'ambiguous')
        self.assertEqual(f(request,PROFILE,SETTINGS,venue(conflict,unknown))[0],'unknown')
        self.assertEqual(f(request,PROFILE,SETTINGS,venue(compatible,unknown))[0],'ambiguous')
        contradictory={**conflict,'allergens':['soy','egg']}
        self.assertEqual(f(request,PROFILE,SETTINGS,venue(contradictory))[0],'unknown')
        self.assertIsNone(f(request,PROFILE,SETTINGS,venue(compatible)))
        self.assertIsNone(f(request,PROFILE,SETTINGS,venue(listing(['soy'],name='Garden Lentil Bowl Deluxe'))))
        self.assertIsNone(f(request,PROFILE,SETTINGS,[{'city':'Jaipur','open':True,'dishes':[conflict]}]))

    def test_cuisine_allergy_routing_requires_an_unambiguous_request(self):
        f=genie.explicit_cuisine_allergy
        self.assertEqual(f('Indian food, I am allergic to soy'),('indian','soy'))
        for text in ('not Indian food, I am allergic to soy', 'If I wanted Indian food, I am allergic to soy',
                     'alternatives to Indian food, I am allergic to soy', 'Indian food',
                     'Indian food, I am allergic to soy and egg'):
            with self.subTest(text=text): self.assertIsNone(f(text))

    async def test_explicit_cuisine_search_applies_active_allergy_without_model(self):
        for restaurants in ([], [{'id':'r','matching_dishes':[{'id':'eligible'}]}]):
            with self.subTest(restaurants=bool(restaurants)):
                tool=AsyncMock(side_effect=[
                    {'status':'OK','data':{'constraints':{'profile_allergens':['soy'],'request_allergens':[]}}},
                    {'status':'OK','data':{'restaurants':restaurants}},
                ])
                with patch.object(genie,'execute_tool',tool), patch.object(genie.groq,'complete',new_callable=AsyncMock) as complete, \
                     patch.dict('os.environ',{'GROQ_API_KEY':'secret','GROQ_MODEL':'test-model'}):
                    events=[event async for event in genie.groq_turn('Indian food, I am allergic to soy',{'history':[]},object())]
                self.assertEqual([c.args[1] for c in tool.await_args_list],['view_cart','search_restaurants'])
                self.assertEqual(tool.await_args_list[1].args[2],{'cuisine':'indian'})
                complete.assert_not_awaited()
                self.assertEqual(any(k=='recommendations' for k,_ in events),bool(restaurants))
                self.assertIn('cross-contact' if restaurants else 'no eligible',str(events).casefold())

    async def test_negated_hypothetical_and_alternative_requests_are_not_forced_to_cuisine_search(self):
        for message in ('not Indian food, I am allergic to soy', 'If I wanted Indian food, I am allergic to soy',
                        'alternatives to Indian food, I am allergic to soy'):
            with self.subTest(message=message):
                mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
                with patch.object(genie,'demo_turn') as demo, \
                     patch.object(genie.groq,'complete',new_callable=AsyncMock,return_value=({'role':'assistant','content':'Please clarify.'},{})) as complete, \
                     patch.dict('os.environ',{'GROQ_API_KEY':'secret','GROQ_MODEL':'test-model'}):
                    events=[event async for event in genie.groq_turn(message,{'history':[]},mcp)]
                demo.assert_not_called(); complete.assert_awaited_once()
                self.assertIn('Please clarify',str(events))

    def test_exact_conflict_unknown_and_ambiguity_are_distinct(self):
        f=genie.explicit_allergen_issue
        self.assertEqual(f('I want Chili Tofu Noodles',PROFILE,SETTINGS,venue(listing(['soy'])))[0], 'conflict')
        self.assertEqual(f('I want Chili Tofu Noodles',PROFILE,SETTINGS,venue(listing(None)))[0], 'unknown')
        self.assertEqual(f('I want Chili Tofu Noodles',PROFILE,SETTINGS,venue(listing(['soy']),listing([])))[0], 'ambiguous')
        self.assertIsNone(f('I want noodles',PROFILE,SETTINGS,venue(listing(['soy']))))
        self.assertIsNone(f('I want Chili Tofu Noodles',PROFILE,SETTINGS,venue(listing([]))))

    async def test_guard_refuses_without_inference_or_mutation_and_offers_only_filtered_results(self):
        for available in (True, False):
            with self.subTest(available=available), tempfile.TemporaryDirectory() as td:
                db = Path(td)/'db'; db.touch()
                candidates = [{'id':'restaurant','matching_dishes':[{'id':'safe','price_paise':100}]}] if available else []
                search = AsyncMock(side_effect=[{'status':'OK','data':{'restaurants':candidates}},
                    {'status':'OK','data':{'total_paise':0,'items':[],'constraints':{'budget_paise':50000}}}])
                mcp = SimpleNamespace(list_tools=AsyncMock())
                records=[]; token=diagnostics.COLLECTOR.set(records)
                try:
                    with patch.object(genie,'DB',str(db)), patch.object(genie.commerce,'profile',return_value=PROFILE), \
                         patch.object(genie.commerce,'settings',return_value=SETTINGS), \
                         patch.object(genie.commerce,'catalog',return_value=venue(listing(['soy']))), \
                         patch.object(genie,'execute_tool',search), patch.object(genie.groq,'complete',new_callable=AsyncMock) as complete, \
                         patch.dict('os.environ',{'GROQ_API_KEY':'secret','GROQ_MODEL':'test-model'}):
                        events=[event async for event in genie.groq_turn('I want Chili Tofu Noodles',{'uid':1,'history':[]},mcp)]
                    complete.assert_not_awaited()
                    self.assertEqual([c.args[1] for c in search.await_args_list], ['search_restaurants','view_cart'])
                    self.assertEqual(any(kind=='recommendations' for kind,_ in events),available)
                    self.assertIn('soy',' '.join(data.get('text','') for kind,data in events if kind=='text'))
                    self.assertNotIn('secret',json.dumps(records))
                finally: diagnostics.COLLECTOR.reset(token)

    async def test_variant_only_conflict_uses_production_guard(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'db'; db.touch()
            tool=AsyncMock(side_effect=[{'status':'OK','data':{'restaurants':[]}},
                {'status':'OK','data':{'total_paise':0,'items':[],'constraints':{'budget_paise':50000}}}])
            variant=listing(['soy'],name='Garden Lentil Bowl (Regular)')
            with patch.object(genie,'DB',str(db)), patch.object(genie.commerce,'profile',return_value=PROFILE), \
                 patch.object(genie.commerce,'settings',return_value=SETTINGS), \
                 patch.object(genie.commerce,'catalog',return_value=venue(variant)), \
                 patch.object(genie,'execute_tool',tool), patch.object(genie.groq,'complete',new_callable=AsyncMock) as complete, \
                 patch.dict('os.environ',{'GROQ_API_KEY':'secret','GROQ_MODEL':'test-model'}):
                events=[x async for x in genie.groq_turn('I want garden lentil bowl',{'uid':1,'history':[]},object())]
            complete.assert_not_awaited()
            self.assertEqual([c.args[1] for c in tool.await_args_list],['search_restaurants','view_cart'])
            self.assertIn('cannot recommend',str(events).casefold())
            self.assertIn('soy',str(events).casefold())

    async def test_empty_meal_state_still_supplies_profile_to_provider(self):
        with tempfile.TemporaryDirectory() as td:
            db=Path(td)/'db'; db.touch(); requests=[]
            def handler(request):
                requests.append(json.loads(request.content))
                return httpx.Response(200, json={'choices':[{'message':{'role':'assistant','content':'Please clarify.'},'finish_reason':'stop'}]})
            http=httpx.AsyncClient(transport=httpx.MockTransport(handler))
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            with patch.object(genie,'DB',str(db)), patch.object(genie.commerce,'profile',return_value=PROFILE), \
                 patch.object(genie.commerce,'settings',return_value=SETTINGS), \
                 patch.object(genie.meal_intent,'read',return_value={'revision':0,'slots':[]}), \
                 patch.object(genie.httpx,'AsyncClient',return_value=http), \
                 patch.dict('os.environ',{'GROQ_API_KEY':'secret','GROQ_MODEL':'test-model'}):
                await anext(genie.groq_turn('Find a meal',{'uid':1,'history':[]},mcp))
            sent=json.dumps(requests[0]['messages'])
            self.assertIn('profile_allergens',sent)
            self.assertIn('soy',sent)
            self.assertNotIn('secret',sent)
