"""Controlled provider checks for PostgreSQL read-only interpreted discovery."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch

from backend import postgres_genie_v19 as subject


def model(arguments,tool='propose_read_only_search'):
    return {'role':'assistant','content':None,'tool_calls':[{'type':'function','function':{'name':tool,'arguments':json.dumps(arguments)}}]}


def dish(identifier,allergens):
    return {'id':identifier,'name':identifier,'kind':'veg','available':True,'jain_friendly':True,
            'allergens':allergens,'price_paise':12000,'spice_level':2}


class ProviderProposalTests(unittest.TestCase):
    def test_only_quoted_literal_filters_and_one_read_only_tool(self):
        proposal=subject.search_proposal('Find millet without soy',model({'food_query':'millet','request_allergens':['soy'],'unsupported':False}))
        self.assertEqual(proposal.food_query,'millet')
        with self.assertRaises(ValueError):subject.search_proposal('Find millet',model({'food_query':'biryani','unsupported':False}))
        with self.assertRaises(ValueError):subject.search_proposal('Find millet',model({'unsupported':False},'place_order'))
        with self.assertRaises(ValueError):subject.search_proposal('Find millet',model({'max_spice_level':True,'unsupported':False}))


class ControlledProviderJourney(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session={'uid':42,'token':'fixture-token','lock':asyncio.Lock()}
        self.user={'id':42,'diet':'veg','allergens':[],'city':'Northport','budget':900}
        self.conf={'version':0};self.catalog=[{'id':'island-97','dishes':[dish('millet',[])]}]
        self.snapshot=(self.user,self.conf,self.catalog,'independent-source')
        self.changes=[]
        self.mock_provider=AsyncMock(return_value=(model({'food_query':'millet','request_allergens':['soy'],'unsupported':False}),{'prompt_tokens':10,'completion_tokens':3}))
        self.mcp_call=AsyncMock(return_value={'status':'OK','data':{'source':'independent-source','restaurants':[{
            'id':'island-97','name':'Unfamiliar house','matching_dishes':[dish('millet',[]),dish('millet soy',['soy'])]}]}})
        @asynccontextmanager
        async def fake_client(token):
            self.assertEqual(token,'fixture-token');yield object()
        self.patches=[patch.dict(os.environ,{'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-model'}),
            patch.object(subject.genie,'guard'),patch.object(subject.genie,'session_for',return_value=self.session),
            patch.object(subject,'owner',return_value=(42,'fixture-digest')),
            patch.object(subject.storage,'context',side_effect=lambda *_:self.snapshot),
            patch.object(subject.genie,'resilient_groq_complete',self.mock_provider),
            patch.object(subject.genie,'client',fake_client),patch.object(subject.genie,'call',self.mcp_call)]
        for item in self.patches:item.start()
        self.addCleanup(lambda:[item.stop() for item in reversed(self.patches)])

    async def turn(self,text):
        response=await subject.chat(SimpleNamespace(message=text),object(),'1','session')
        chunks=[]
        async for chunk in response.body_iterator:chunks.append(chunk.decode() if isinstance(chunk,bytes) else chunk)
        return ''.join(chunks)

    async def test_provider_interpretation_requires_review_then_calls_read_only_mcp(self):
        first=await self.turn('Find millet without soy')
        self.assertIn('confirm search',first);self.assertIn('soy',first);self.assertEqual(self.mcp_call.await_count,0)
        second=await self.turn('confirm search')
        self.assertIn('event: recommendations',second);self.assertIn('"id": "millet"',second)
        self.assertIn('"read_only": true',second)
        self.assertNotIn('millet soy',second)
        self.assertEqual(self.mcp_call.await_count,1)
        self.assertEqual(self.mcp_call.call_args.args[1],'search_restaurants')
        self.assertEqual(self.mcp_call.call_args.args[2],{'food_query':'millet'})
        self.assertNotIn('postgres_search_review',self.session)

    async def test_unsupported_and_stale_requests_never_call_mcp(self):
        self.mock_provider.return_value=(model({'unsupported':True}),{})
        self.assertIn('cannot safely interpret',await self.turn('Place my order'))
        self.mock_provider.return_value=(model({'food_query':'millet','unsupported':False}),{})
        await self.turn('Find millet')
        self.snapshot=(self.user,{'version':1},self.catalog,'independent-source')
        self.assertIn('changed',await self.turn('confirm search'))
        self.assertEqual(self.mcp_call.await_count,0)

    async def test_cancel_discards_review_without_effect(self):
        await self.turn('Find millet without soy')
        self.assertIn('cancelled',await self.turn('cancel search'))
        self.assertEqual(self.mcp_call.await_count,0)
        self.assertNotIn('postgres_search_review',self.session)


if __name__=='__main__':unittest.main()
