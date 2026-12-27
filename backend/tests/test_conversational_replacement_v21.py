"""Controlled provider tool calls; this is not live-model acceptance."""
import asyncio
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from backend import commerce, genie, proposals
from backend.tests.test_targeted_repair_v20 import TargetedRepairTest


class ConversationalReplacementTest(unittest.TestCase):
    def setUp(self):
        TargetedRepairTest.setUp(self)
        self.scope=proposals.advance_scope(self.db,1,'independent-session')
        self.session={'uid':1,'history':[],'_chat_scope':self.scope,'proposal_ids':set()}

    def tearDown(self):
        TargetedRepairTest.tearDown(self)

    def turn(self,arguments,message=None):
        message = message or "Find a replacement for Menu sun."
        tool_call={'id':'independent-call','type':'function','function':{'name':'review_cart_replacement','arguments':json.dumps(arguments)}}
        response=({'role':'assistant','content':None,'tool_calls':[tool_call]}, {})
        async def local_call(mcp,name,args):
            self.assertEqual(name,'view_cart')
            return {'status':'OK','data':commerce.view(self.db,1,self.catalog)}
        async def run():
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            with patch.object(genie,'DB',self.db), patch.object(genie,'call',side_effect=local_call), \
                 patch.object(genie,'resilient_groq_complete',AsyncMock(return_value=response)), \
                 patch.dict(os.environ,{'GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only'}):
                return [item async for item in genie.groq_turn(message,self.session,mcp)]
        return asyncio.run(run())

    def test_provider_tool_creates_review_only_and_preserves_other_item(self):
        events=self.turn({'target_dish_id':'sun','lower_spice':True,'lower_price':True},'Find a cheaper and milder replacement for Menu sun.')
        review=next(data for kind,data in events if kind=='replacement_review')
        self.assertTrue(review['proposals'])
        self.assertEqual({i['dish_id'] for i in commerce.view(self.db,1,self.catalog)['items']},{'sun','fern'})
        chosen=next(p for p in review['proposals'] if p['review']['targeted_replacement']['candidate_dish_id']=='cloud')
        self.assertIn(chosen['proposal_id'],self.session['proposal_ids'])
        after=proposals.apply(self.db,1,chosen['proposal_id'])
        self.assertEqual({i['dish_id'] for i in after['items']},{'cloud','fern'})

    def test_unresolved_or_ambiguous_interpretations_do_not_create_review(self):
        for args in ({'target_dish_id':None}, {'target_dish_id':'sun','unresolved_requirements':['no sesame']},
                     {'target_dish_id':'not-in-cart'}, {'target_dish_id':'sun','invented_filter':True}):
            self.session['proposal_ids']=set()
            events=self.turn(args)
            self.assertNotIn('replacement_review',[kind for kind,_ in events])
            self.assertFalse(self.session['proposal_ids'])
        self.assertEqual({i['dish_id'] for i in commerce.view(self.db,1,self.catalog)['items']},{'sun','fern'})

    def test_provider_cannot_omit_requested_filter_or_change_target(self):
        message='Find a cheaper and milder replacement for Menu sun.'
        for args in (
            {'target_dish_id':'sun','lower_price':True},
            {'target_dish_id':'fern','lower_price':True,'lower_spice':True},
        ):
            self.assertNotIn('replacement_review',[kind for kind,_ in self.turn(args,message)])

    def test_cart_change_invalidates_review(self):
        review=next(data for kind,data in self.turn({'target_dish_id':'sun'}) if kind=='replacement_review')
        commerce.update_cart(self.db,1,self.catalog,'fern',2,'set',None,None,None,None,False)
        with self.assertRaises(commerce.Rejected):
            proposals.apply(self.db,1,review['proposals'][0]['proposal_id'])

    def test_openai_provider_tool_uses_same_review_path(self):
        response=Mock()
        response.json.return_value={'status':'completed','usage':{},'output':[{'type':'function_call',
            'name':'review_cart_replacement','call_id':'fixture-call','arguments':json.dumps({'target_dish_id':'sun','lower_price':True})}]}
        async def local_call(mcp,name,args):
            return {'status':'OK','data':commerce.view(self.db,1,self.catalog)}
        async def run():
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            with patch.object(genie,'DB',self.db), patch.object(genie,'call',side_effect=local_call), \
                 patch('httpx.AsyncClient.post',AsyncMock(return_value=response)), \
                 patch.dict(os.environ,{'OPENAI_API_KEY':'fixture-only','OPENAI_MODEL':'fixture-only'}):
                return [item async for item in genie.openai_turn('Find a cheaper replacement for Menu sun.',self.session,mcp)]
        events=asyncio.run(run())
        self.assertIn('replacement_review',[kind for kind,_ in events])
        self.assertEqual({i['dish_id'] for i in commerce.view(self.db,1,self.catalog)['items']},{'sun','fern'})

if __name__=='__main__':unittest.main()
