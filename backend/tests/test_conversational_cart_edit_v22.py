"""Controlled-provider review of general cart edits; no live model claims."""
import asyncio
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,Mock,patch

from backend import commerce,genie,proposals
from backend.tests.test_targeted_repair_v20 import TargetedRepairTest


class CartEditReviewTest(unittest.TestCase):
    def setUp(self):
        TargetedRepairTest.setUp(self)
        self.scope=proposals.advance_scope(self.db,1,'independent-session')
        self.session={'uid':1,'history':[],'_chat_scope':self.scope,'proposal_ids':set()}

    def tearDown(self):TargetedRepairTest.tearDown(self)

    def turn(self,arguments,provider='groq',tool='review_cart_edit',message=None):
        if message is None:
            if tool=='review_order_requirements':
                message=('Require Jain and avoid sesame and whole order budget under ₹600.01 and spice level at most 3.'
                         if 'requested_diet' in arguments else 'Spice level at most 4.')
            elif arguments.get('operation')=='remove':
                message='Remove Menu sun.'
            else:
                message='Set Menu sun to two.'
        raw=json.dumps(arguments)
        async def local_call(mcp,name,args):
            self.assertEqual(name,'view_cart')
            return {'status':'OK','data':commerce.view(self.db,1,self.catalog)}
        async def run():
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            if provider=='groq':
                response=({'role':'assistant','content':None,'tool_calls':[{'id':'synthetic','type':'function','function':{'name':tool,'arguments':raw}}]}, {})
                with patch.object(genie,'DB',self.db),patch.object(genie,'call',side_effect=local_call),patch.object(genie,'resilient_groq_complete',AsyncMock(return_value=response)),patch.dict(os.environ,{'GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only'}):
                    return [item async for item in genie.groq_turn(message,self.session,mcp)]
            response=Mock();response.json.return_value={'status':'completed','usage':{},'output':[{'type':'function_call','name':tool,'call_id':'synthetic','arguments':raw}]}
            with patch.object(genie,'DB',self.db),patch.object(genie,'call',side_effect=local_call),patch('httpx.AsyncClient.post',AsyncMock(return_value=response)),patch.dict(os.environ,{'OPENAI_API_KEY':'fixture-only','OPENAI_MODEL':'fixture-only'}):
                return [item async for item in genie.openai_turn(message,self.session,mcp)]
        return asyncio.run(run())

    def test_reviewed_quantity_preserves_unrelated_selection_and_constraints(self):
        before=commerce.view(self.db,1,self.catalog)
        events=self.turn({'target_dish_id':'sun','operation':'set','quantity':2})
        review=next(data for kind,data in events if kind=='cart_edit_review')
        self.assertEqual(commerce.view(self.db,1,self.catalog),before)
        self.assertEqual(self.session['history'][-2]['content'],'Set Menu sun to two.')
        self.assertNotIn('target_dish_id',json.dumps(self.session['history']))
        item=review['proposals'][0];self.assertEqual(item['review']['cart_change']['after_quantity'],2)
        self.assertEqual({x['dish_id']:x['quantity'] for x in item['review']['snapshot']['items']},{'sun':2,'fern':1})
        result=proposals.apply(self.db,1,item['proposal_id'])
        self.assertEqual({x['dish_id']:x['quantity'] for x in result['items']},{'sun':2,'fern':1})
        self.assertEqual(result['constraints'],before['constraints'])
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,item['proposal_id'])

    def test_openai_removal_requires_explicit_review(self):
        events=self.turn({'target_dish_id':'sun','operation':'remove'},'openai')
        proposal=next(data for kind,data in events if kind=='cart_edit_review')['proposals'][0]
        self.assertEqual(len(commerce.view(self.db,1,self.catalog)['items']),2)
        result=proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual([x['dish_id'] for x in result['items']],['fern'])

    def test_ambiguous_unknown_and_unresolved_do_not_review(self):
        for args in ({'target_dish_id':None,'operation':'remove'},
                     {'target_dish_id':'unknown','operation':'remove'},
                     {'target_dish_id':'sun','operation':'set','quantity':3,'unresolved_requirements':['exclude sesame']},
                     {'target_dish_id':'sun','operation':'remove','quantity':1}):
            self.assertNotIn('cart_edit_review',[kind for kind,_ in self.turn(args)])
        self.assertEqual(len(commerce.view(self.db,1,self.catalog)['items']),2)

    def test_stale_review_and_cross_owner_are_rejected(self):
        proposal=next(data for kind,data in self.turn({'target_dish_id':'sun','operation':'set','quantity':2}) if kind=='cart_edit_review')['proposals'][0]
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,2,proposal['proposal_id'])
        commerce.update_cart(self.db,1,self.catalog,'fern',2,'set',None,None,None,None,False)
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal['proposal_id'])

    def test_catalog_price_change_invalidates_approval(self):
        proposal=next(data for kind,data in self.turn({'target_dish_id':'sun','operation':'remove'}) if kind=='cart_edit_review')['proposals'][0]
        from backend.dev_api import connect
        with connect(self.db) as db:
            current=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            current[0]['dishes'][0]['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(current),))
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal['proposal_id'])

    def test_model_cannot_mix_review_with_another_tool_effect(self):
        calls=[{'id':'edit','type':'function','function':{'name':'review_cart_edit','arguments':json.dumps({'target_dish_id':'sun','operation':'remove'})}},
               {'id':'other','type':'function','function':{'name':'add_to_cart','arguments':'{}'}}]
        async def local_call(mcp,name,args):
            self.assertEqual(name,'view_cart');return {'status':'OK','data':commerce.view(self.db,1,self.catalog)}
        async def run():
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            with patch.object(genie,'DB',self.db),patch.object(genie,'call',side_effect=local_call),patch.object(genie,'resilient_groq_complete',AsyncMock(return_value=({'role':'assistant','content':None,'tool_calls':calls},{}))),patch.dict(os.environ,{'GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only'}):
                return [event async for event in genie.groq_turn('Change my cart.',self.session,mcp)]
        self.assertNotIn('cart_edit_review',[kind for kind,_ in asyncio.run(run())])
        self.assertEqual(len(commerce.view(self.db,1,self.catalog)['items']),2)

    def test_budget_blocks_increase_and_reduction_can_recover_invalid_cart(self):
        with self.assertRaises(commerce.Rejected):
            proposals.create(self.db,1,'cart_edit',target='sun',cart_edit={'operation':'set','quantity':20})
        from backend.dev_api import connect
        with connect(self.db) as db:db.execute('UPDATE users SET budget=1 WHERE id=1')
        result=proposals.create(self.db,1,'cart_edit',target='sun',cart_edit={'operation':'remove','quantity':None})
        self.assertEqual(result['status'],'RECONCILIATION_REQUIRED')
        cart=proposals.apply(self.db,1,result['proposals'][0]['proposal_id'])
        self.assertFalse(cart['checkout_ready']);self.assertEqual([i['dish_id'] for i in cart['items']],['fern'])

    def test_combined_requirements_review_preserves_account_and_unrelated_cart(self):
        before=commerce.view(self.db,1,self.catalog)
        events=self.turn({'requested_diet':'jain','request_allergens':['sesame'],
            'budget_paise':60000,'budget_scope':'food_subtotal','max_spice_level':3},tool='review_order_requirements')
        proposal=next(data for kind,data in events if kind=='order_requirements_review')['proposals'][0]
        self.assertEqual(commerce.view(self.db,1,self.catalog),before)
        self.assertFalse(proposal['review']['snapshot']['checkout_ready'])
        result=proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertFalse(result['checkout_ready'])
        self.assertEqual({i['dish_id'] for i in result['items']},{'sun','fern'})
        self.assertEqual(result['constraints']['profile_allergens'],['peanut'])
        self.assertEqual(result['constraints']['request_allergens'],['sesame'])
        self.assertEqual(result['constraints']['request_diet'],'jain')
        self.assertEqual(result['constraints']['budget_paise'],60000)
        self.assertEqual(result['constraints']['max_spice_level'],3)

    def test_requirements_ambiguous_invalid_or_stale_do_not_apply(self):
        for args in ({'budget_paise':50000}, {'request_allergens':['']},
                     {'max_spice_level':3,'unresolved_requirements':['avoid a particular cuisine']}, {}):
            self.assertNotIn('order_requirements_review',[kind for kind,_ in self.turn(args,tool='review_order_requirements')])
        proposal=next(data for kind,data in self.turn({'max_spice_level':4},'openai','review_order_requirements') if kind=='order_requirements_review')['proposals'][0]
        commerce.update_cart(self.db,1,self.catalog,'fern',2,'set',None,None,None,None,False)
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal['proposal_id'])


    def test_legacy_reviews_independently_check_conditions_and_scope(self):
        cases = [
            ('review_cart_edit', {'target_dish_id':'sun','operation':'set','quantity':2},
             'Set Menu sun to two only if the total is under ₹300.'),
            ('review_cart_edit', {'target_dish_id':'sun','operation':'remove'}, 'Do not remove Menu sun.'),
            ('review_order_requirements', {'request_allergens':['sesame']},
             'Avoid sesame and require Jain.'),
            ('review_order_requirements', {'max_spice_level':3},
             'Spice level at most 3 unless the delivery is fast.'),
        ]
        for tool,args,message in cases:
            events=self.turn(args,tool=tool,message=message)
            self.assertFalse(any(kind in ('cart_edit_review','order_requirements_review') for kind,_ in events))


if __name__=='__main__':unittest.main()
