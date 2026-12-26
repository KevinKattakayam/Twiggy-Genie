"""Exercise the deterministic provider function without importing the web stack."""
import ast
import asyncio
from pathlib import Path
import re
import unittest

from backend.demo_intent import explicit_allergen_request, literal_cuisine_query, literal_food_query, literal_restaurant_query


source = Path(__file__).resolve().parents[1] / 'genie.py'
tree = ast.parse(source.read_text(encoding='utf-8'))
function = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == 'demo_turn')
module = ast.Module(body=[function], type_ignores=[])
code = compile(ast.fix_missing_locations(module), str(source), 'exec')
namespace = {'re':re, 'LABELS':{'search_restaurants':'Search', 'view_cart':'Cart'},
             'literal_food_query':literal_food_query, 'literal_cuisine_query':literal_cuisine_query,
             'literal_restaurant_query':literal_restaurant_query,
             'explicit_allergen_request':explicit_allergen_request,
             'normalize_allergen':lambda value: {'groundnut':'peanut'}.get(value.casefold(), value.casefold())}
exec(code, namespace)
demo_turn = namespace['demo_turn']


class DemoTurnTest(unittest.TestCase):
    def run_turn(self, message, responses):
        calls = []
        async def execute(_mcp, name, arguments):
            calls.append((name, arguments))
            return responses.pop(0)
        namespace['execute_tool'] = execute
        async def collect():
            return [event async for event in demo_turn(message, object())]
        return asyncio.run(collect()), calls

    def test_prawn_and_egg_requests_search_literal_food_without_mutation(self):
        for message, dish in (('I want prawn curry', 'prawn curry'),
                              ('Could I get pumpkin stew?', 'pumpkin stew')):
            with self.subTest(message=message):
                events, calls = self.run_turn(message, [
                    {'status':'OK','data':{'restaurants':[]}}
                ])
                self.assertEqual(calls, [('search_restaurants', {'food_query':dish})])
                text = ' '.join(payload['text'] for kind,payload in events if kind == 'text')
                self.assertIn(dish, text)
                self.assertIn('active saved limits', text)
                self.assertIn('alternative', text)
                self.assertFalse({'add_to_cart','place_order'} & {name for name,_ in calls})

    def test_sesame_restricted_cuisine_uses_catalog_label_and_structured_search(self):
        events, calls = self.run_turn('Browse Italian cuisine, allergy to sesame', [
            {'status':'OK','data':{'constraints':{'profile_allergens':['sesame'],'request_allergens':[]}}},
            {'status':'OK','data':{'restaurants':[{'cuisine':'Italian','matching_dishes':[
                {'id':'D','name':'Vegetable Noodles','allergens':[]}]}]}}
        ])
        self.assertEqual(calls, [('view_cart', {}), ('search_restaurants', {'cuisine':'italian'})])
        self.assertIn('recommendations', [kind for kind,_ in events])
        text = ' '.join(payload['text'] for kind,payload in events if kind == 'text')
        self.assertIn('active profile and order restrictions', text)
        self.assertIn('cannot rule out kitchen cross-contact', text)
        self.assertIn('alternative', text)
        self.assertFalse({'add_to_cart','place_order'} & {name for name,_ in calls})

    def test_unstored_request_allergen_stops_before_search(self):
        events, calls = self.run_turn('Browse Italian cuisine, allergy to sesame', [
            {'status':'OK','data':{'constraints':{'profile_allergens':[],'request_allergens':[]}}}
        ])
        self.assertEqual(calls, [('view_cart', {})])
        text = ' '.join(payload['text'] for kind,payload in events if kind == 'text')
        self.assertIn('not active on this order', text)
        self.assertFalse({'search_restaurants','add_to_cart','place_order'} & {name for name,_ in calls})

    def test_unrecognized_exclusion_does_not_fall_through_to_cuisine_search(self):
        events, calls = self.run_turn('Chinese food, no soy', [])
        text = ' '.join(payload['text'] for kind,payload in events if kind == 'text')
        self.assertIn('cannot safely identify', text)
        self.assertEqual(calls, [])

    def test_named_restaurant_is_searched_as_restaurant_and_not_as_menu_instruction(self):
        events, calls = self.run_turn('Show the menu at Amber Lantern 42', [
            {'status':'OK','data':{'restaurants':[]}}
        ])
        self.assertEqual(calls, [('search_restaurants', {'restaurant_query':'amber lantern 42'})])
        text = ' '.join(payload['text'] for kind,payload in events if kind == 'text')
        self.assertIn('could not find a listed restaurant', text)
        self.assertIn('No item was added', text)
        self.assertFalse({'add_to_cart','place_order'} & {name for name,_ in calls})


if __name__ == '__main__':
    unittest.main()
