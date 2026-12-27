"""Conservative workflow grammar and authoritative-prerequisite checks."""
import unittest
from unittest.mock import AsyncMock,MagicMock,patch
from types import SimpleNamespace
from backend import genie,workflow_routing
from tools.connected_flagship_acceptance import synthetic_phase

class WorkflowGrammarTest(unittest.TestCase):
    def test_isolated_mock_provider_does_not_depend_on_skipped_turns_or_other_sessions(self):
        first=[{'role':'user','content':'Plan three meals.\n\nCurrent meal slots: {}'}]
        self.assertEqual(synthetic_phase(first),'intent')
        self.assertEqual(synthetic_phase(first),'intent')
        self.assertEqual(synthetic_phase([{'role':'user','content':'Find a basket for the meals.'}]),'allocation')
        self.assertEqual(synthetic_phase([{'role':'user','content':'Repair the meals.'}]),'repair')
    def test_explicit_approved_workflow_variants(self):
        cases={
            'Find one complete basket for all the meal slots.':('allocation',None),
            'Please build a full basket for my meals.':('allocation',None),
            'Show the meal plan for these meal slots.':('allocation',None),
            'Repair my basket.':('repair',None),
            'Please fix the meals keeping the locked choices and all other unaffected items.':('repair',None),
            'One selected dish is unavailable. Repair the meals, preserving the locked choice and all other unaffected selections.':('repair',1),
            'Please repair the meals after the unavailable item.':('repair',1),
        }
        for text,expected in cases.items():
            with self.subTest(text=text):
                result=workflow_routing.classify(text);self.assertIsNotNone(result)
                self.assertEqual((result.action,result.asserted_unavailable_items),expected)
    def test_non_actions_and_unhandled_constraints_never_route(self):
        texts=['Do not repair the meals.','Would you repair the meals?',
               'What if one dish is unavailable? Repair the meals.',
               'Repair my basket without milk.','Repair the first meal.',
               'Find a basket for my meals under 500 rupees.',
               'Find a basket for my meals but make it vegan.',
               'Find restaurants with a complete basket.',
               'What does repair mean?', 'Can you repair the meals?',
               'Repair my basket and place the order.',
               'Maybe repair my basket.', 'Repair my basket except the second dish.', 'Fix the order.',
               'Create one order for my meals.']
        for text in texts:
            with self.subTest(text=text): self.assertIsNone(workflow_routing.classify(text))

    def test_explicit_preservation_is_not_dropped(self):
        request=workflow_routing.classify('One selected dish is unavailable. Repair the meals, preserving the locked choice and all other unaffected selections.')
        self.assertTrue(request.preserve_unaffected)
        self.assertFalse(workflow_routing.classify('Repair my basket.').preserve_unaffected)

    def test_model_basket_actions_cannot_silently_drop_new_constraints(self):
        for text in ('Repair the meals without dairy.','Find a basket for my meals under 500.',
                     'Repair the first meal.','Would you repair the basket?',
                     'Do not repair the meals.'):
            with self.subTest(text=text): self.assertIsNotNone(workflow_routing.basket_blocker(text))

class WorkflowStateTest(unittest.IsolatedAsyncioTestCase):
    async def check_route(self,message,status,restaurants,assignment=None,cart=None,slots=None,evidence=None):
        slots=slots or [{'id':'first','locked':False},{'id':'second','locked':True}]
        state={'status':status}
        if assignment is not None: state['assignment']=assignment
        state.update(evidence or {})
        with patch.object(genie.meal_intent,'read',return_value={'revision':2,'slots':slots}), \
             patch.object(genie.meal_intent,'reconciliation',return_value=state), \
             patch.object(genie,'connect',return_value=MagicMock()), \
             patch.object(genie.commerce,'catalog',return_value=restaurants), \
             patch.object(genie,'view',new=AsyncMock(return_value={'items':cart if cart is not None else [],'cart_version':4})):
            route=await genie.eligible_workflow(message,{'uid':1},object())
            return route[0].action if route else None
    async def test_allocation_requires_no_accepted_basket_and_empty_cart(self):
        msg='Find a complete basket for my meals.'
        self.assertEqual(await self.check_route(msg,'NONE',[]),'allocation')
        self.assertIsNone(await self.check_route(msg,'CONSISTENT',[]))
        self.assertIsNone(await self.check_route(msg,'NONE',[],cart=[{'dish_id':'other'}]))
    async def test_repair_uses_known_unavailable_assignments_including_locked(self):
        catalog=[{'open':True,'dishes':[{'id':'a','available':False},{'id':'b','available':True}]}]
        assignment={'first':'a','second':'b'}
        evidence={'verification':{'status':'INVALID'}}
        self.assertEqual(await self.check_route('Repair my basket.','REQUIRES_REVALIDATION',catalog,assignment,evidence=evidence),'repair')
        locked=[{'id':'first','locked':True},{'id':'second','locked':False}]
        self.assertEqual(await self.check_route('Repair my basket.','REQUIRES_REVALIDATION',catalog,assignment,slots=locked,evidence=evidence),'repair')
        self.assertIsNone(await self.check_route('Repair my basket.','NONE',catalog,assignment))
        self.assertIsNone(await self.check_route('Repair my basket.','SUPERSEDED',catalog,assignment))
        self.assertIsNone(await self.check_route('Repair my basket.','REQUIRES_RECONCILIATION',catalog,assignment))
        unknown=[{'open':True,'dishes':[{'id':'a','available':None},{'id':'b','available':True}]}]
        self.assertIsNone(await self.check_route('One selected dish is unavailable. Repair the meals.',
                                                 'REQUIRES_REVALIDATION',unknown,assignment,evidence=evidence))
    async def test_repair_routes_verified_structural_change_and_policy_conflict(self):
        catalog=[{'open':True,'dishes':[{'id':'a','available':True},{'id':'b','available':True}]}]
        assignment={'first':'a','second':'b'}
        changed={'slot_changes':{'added':['third'],'removed':['second']}}
        slots=[{'id':'first','locked':True},{'id':'third','locked':False}]
        self.assertEqual(await self.check_route('Repair my basket.','REQUIRES_RECONCILIATION',
                         catalog,assignment,slots=slots,evidence=changed),'repair')
        evidence={'verification':{'status':'INVALID','reasons':['budget']}}
        self.assertEqual(await self.check_route('Repair my basket.','SUPERSEDED',catalog,assignment,evidence=evidence),'repair')
        self.assertIsNone(await self.check_route('One selected dish is unavailable. Repair the meals.',
                                                'SUPERSEDED',catalog,assignment,evidence=evidence))
    async def test_multiple_affected_and_singular_assertion(self):
        catalog=[{'open':True,'dishes':[{'id':'a','available':False},{'id':'b','available':False}]}]
        assignment={'first':'a','second':'b'}
        evidence={'verification':{'status':'INVALID'}}
        self.assertEqual(await self.check_route('Repair my basket.','REQUIRES_REVALIDATION',catalog,assignment,evidence=evidence),'repair')
        self.assertIsNone(await self.check_route('One selected dish is unavailable. Repair the meals.',
                                                'REQUIRES_REVALIDATION',catalog,assignment,evidence=evidence))

    def test_spice_request_grammar_does_not_guess_negations_or_hypotheticals(self):
        from backend import workflow_routing
        self.assertTrue(workflow_routing.qualitative_spice('Please make my meal spicy.'))
        self.assertTrue(workflow_routing.qualitative_spice('I want a spicier meal.'))
        for text in ('Do not make my meal spicy','If I make my meal spicy','Make my meal spicy level 3',
                     'Search for spicy food','Make my meal not too spicy','I want mild food', '"Make my meal spicy"'):
            self.assertFalse(workflow_routing.qualitative_spice(text))

    async def test_revision_or_cart_race_stops_before_proposal(self):
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        session={'uid':1,'history':[],'token':'synthetic'}
        with patch.object(genie.meal_intent,'read',return_value={'revision':3,'slots':[{'id':'a'}]}), \
             patch.object(genie,'view',new=AsyncMock(return_value={'cart_version':8})), \
             patch.object(genie.proposals,'create') as create:
            events=[e async for e in genie.groq_turn('Find a basket for my meals.',session,mcp,workflow_action='allocation',workflow_revision=2,workflow_cart_version=8)]
            self.assertIn('requirements changed',events[0][1]['text'])
            events=[e async for e in genie.groq_turn('Find a basket for my meals.',session,mcp,workflow_action='allocation',workflow_revision=3,workflow_cart_version=7)]
            self.assertIn('cart changed',events[0][1]['text'])
            create.assert_not_called()
