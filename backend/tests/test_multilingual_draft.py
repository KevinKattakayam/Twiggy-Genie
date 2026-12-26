"""Independent synthetic provider-output cases, not live-model acceptance."""
import unittest
from backend import multilingual_draft as language, request_intelligence

class MultilingualDraftTest(unittest.TestCase):
    def test_equivalent_english_and_romanized_hindi_safety_constraints(self):
        english='Two vegetarian meals, no peanuts, at most 450 rupees total.'
        mixed='Do veg meals chahiye, moongfali bilkul nahi, kul budget 450 rupaye.'
        def proposal(phrases):
            return {'requirements':[
                {'field':'quantity','value':2,'evidence':phrases[0]},
                {'field':'diet','value':'veg','evidence':phrases[1]},
                {'field':'allergens','value':['peanut'],'evidence':phrases[2]},
                {'field':'budget_paise','value':45000,'evidence':phrases[3]},
                {'field':'budget_scope','value':'food_subtotal','evidence':phrases[3]}], 'clarifications':[]}
        en=language.review_draft(english,proposal(['Two','vegetarian','no peanuts','450 rupees total']),revision=1)
        hi=language.review_draft(mixed,proposal(['Do','veg','moongfali bilkul nahi','kul budget 450 rupaye']),revision=1)
        self.assertEqual(en['state'],hi['state'])
        user={'diet':'jain','allergens':['sesame'],'budget':600};conf={}
        comp=request_intelligence.compose(user,conf,request_intelligence.RequestState.model_validate(hi['state']))
        self.assertEqual(comp['diet_requirements'],['jain','veg'])
        self.assertEqual(set(comp['allergens']),{'peanut','sesame'})
        self.assertEqual(comp['budget_paise'],45000)
        self.assertEqual((hi['status'],hi['authorization']),('REVIEW_REQUIRED','NOT_GRANTED'))
        self.assertEqual(comp['status'],'NEEDS_USER_DECISION')

    def test_devanagari_qualitative_spice_is_unresolved(self):
        message='दो शाकाहारी खाने चाहिए, एक कम तीखा हो।'
        draft=language.review_draft(message,{'requirements':[{'field':'quantity','value':2,'evidence':'दो'},
            {'field':'diet','value':'veg','evidence':'शाकाहारी'}], 'clarifications':['qualitative_spice','reference']},revision=2)
        self.assertEqual(set(draft['state']['unresolved']),{'qualitative_spice','reference','interpretation_review'})
        self.assertFalse(any(r['field']=='max_spice_level' for r in draft['state']['requirements']))

    def test_correction_is_not_silently_applied(self):
        message='Pehle wale ko mat badlo, dusre ka budget kam karo.'
        draft=language.review_draft(message,{'requirements':[{'field':'budget_paise','value':25000,
            'evidence':'budget kam karo','action':'replace'}], 'clarifications':['reference']},revision=3)
        self.assertEqual(draft['state']['requirements'],[])
        self.assertIn('correction',draft['state']['unresolved'])
        self.assertEqual(draft['review_items'][0]['action'],'replace')

    def test_budget_scope_ambiguity_requires_clarification(self):
        draft=language.review_draft('Budget 200 rupaye',{'requirements':[{'field':'budget_paise',
            'value':20000,'evidence':'200 rupaye'}]},revision=1)
        self.assertIn('budget_scope',draft['state']['unresolved'])

    def test_rejects_invented_evidence_invalid_value_and_authorization(self):
        message='Aaj kuch halka khana hai.'
        for payload in [
            {'requirements':[{'field':'diet','value':'jain','evidence':'Jain'}]},
            {'requirements':[{'field':'quantity','value':'2','evidence':'khana'}]},
            {'requirements':[{'field':'min_spice_level','value':0,'evidence':'halka'}]},
            {'requirements':[], 'checkout_authorized':True},
        ]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                language.review_draft(message,payload,revision=1)

    def test_schema_is_bounded_and_no_commerce_authority(self):
        tool=language.tool_definition()
        self.assertEqual(tool['function']['name'],'propose_customer_requirements')
        self.assertNotIn('place_order',str(tool))
        with self.assertRaises(ValueError):language.review_draft('x'*4001,{},revision=1)
        with self.assertRaises(ValueError):language.review_draft('hello',{},revision=True)

class ProviderInteractionTest(unittest.IsolatedAsyncioTestCase):
    async def test_provider_is_restricted_to_one_non_authorizing_interpretation_tool(self):
        import json
        async def provider(messages,tools):
            self.assertEqual(len(messages),2)
            self.assertEqual([x['function']['name'] for x in tools],['propose_customer_requirements'])
            return ({'role':'assistant','tool_calls':[{'type':'function','function':{
                'name':'propose_customer_requirements','arguments':json.dumps({'requirements':[
                    {'field':'diet','value':'veg','evidence':'shakahari'}]})}}]}, {})
        result=await language.interpret('Mujhe shakahari khana chahiye',1,provider)
        self.assertEqual(result['status'],'REVIEW_REQUIRED')
        self.assertEqual(result['authorization'],'NOT_GRANTED')
        self.assertIn('interpretation_review',result['state']['unresolved'])

    async def test_provider_cannot_call_commerce_or_return_duplicate_fields(self):
        async def provider(messages,tools):
            return ({'role':'assistant','tool_calls':[{'type':'function','function':{
                'name':'place_order','arguments':'{}'}}]}, {})
        with self.assertRaises(ValueError):await language.interpret('please wait',1,provider)
        async def duplicate(messages,tools):
            return ({'role':'assistant','tool_calls':[{'type':'function','function':{
                'name':'propose_customer_requirements','arguments':'{"requirements":[],"requirements":[]}'}}]}, {})
        with self.assertRaises(ValueError):await language.interpret('please wait',1,duplicate)

if __name__ == '__main__': unittest.main()
