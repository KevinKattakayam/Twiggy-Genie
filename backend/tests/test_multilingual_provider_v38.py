"""Configured-provider multilingual review through actual application and MCP."""
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import httpx

from backend.tests.test_request_checkpoint import make_db


BOOTSTRAP = r'''
import httpx,json,sys,uvicorn
from backend import genie, provider_openai_normalized
async def synthetic_provider(http,key,model,messages,tools):
    text=messages[-1]['content']
    if text.startswith('थोड़ा कम तीखा दिखाइए'):
        data={'refine_previous':True,'criteria':{'max_spice_level':2},'unresolved':[]}
        return ({'role':'assistant','tool_calls':[{'id':'fixture-refine','type':'function','function':{
            'name':'find_matching_listings','arguments':json.dumps(data)}}]},
            {'prompt_tokens':24,'completion_tokens':9})
    if text.startswith('पहला विकल्प दो जोड़िए'):
        assert any(tool['function']['name']=='review_compound_cart' for tool in tools)
        data={'operations':[{'operation':'add','target':'पहला विकल्प','quantity':2,
                              'evidence':'पहला विकल्प दो जोड़िए'}]}
        if 'Garden Millet Bowl मत जोड़िए' in text:
            data['operations'].append({'operation':'add','target':'Garden Millet Bowl','negated':True,
                                       'evidence':'Garden Millet Bowl मत जोड़िए'})
        if 'only if under ₹400 total' in text:
            data['requirements_evidence']='only if under ₹400 total'
        return ({'role':'assistant','tool_calls':[{'id':'fixture-ref','type':'function','function':{
            'name':'review_compound_cart','arguments':json.dumps(data,ensure_ascii=False)}}]},
            {'prompt_tokens':22,'completion_tokens':10})
    if text.startswith('पहला विकल्प एक जोड़िए'):
        data={'operations':[{'operation':'add','target':'पहला विकल्प','quantity':1,
                            'evidence':'पहला विकल्प एक जोड़िए'}]}
        return ({'role':'assistant','tool_calls':[{'id':'fixture-correction','type':'function','function':{
            'name':'review_compound_cart','arguments':json.dumps(data,ensure_ascii=False)}}]},
            {'prompt_tokens':22,'completion_tokens':10})
    if text.startswith('चेकआउट की समीक्षा दिखाइए'):
        assert any(tool['function']['name']=='review_checkout' for tool in tools)
        return ({'role':'assistant','tool_calls':[{'id':'fixture-review','type':'function','function':{
            'name':'review_checkout','arguments':json.dumps({
                'review_quote':'चेकआउट की समीक्षा दिखाइए','unresolved_requirements':[]})}}]},
            {'prompt_tokens':25,'completion_tokens':12})
    if 'millet' in text and ('दो सौ' in text or 'two hundred' in text):
        assert any(tool['function']['name']=='find_matching_listings' for tool in tools)
        criteria={'food_query':'millet','requested_diet':'jain','request_allergens':['sesame'],
                  'budget_paise':20000,'budget_scope':'per_item','max_spice_level':2}
        if '60 मिनट' in text:
            criteria['max_eta_minutes']=60
        unresolved=[]
        if 'एलर्जी है' in text:
            criteria.update(budget_scope='unknown',request_allergens=[])
            unresolved=['budget_scope','quantity','allergens']
        return ({'role':'assistant','tool_calls':[{'id':'fixture-discovery','type':'function','function':{
            'name':'find_matching_listings','arguments':json.dumps({'criteria':criteria,'unresolved':unresolved})}}]},
            {'prompt_tokens':29,'completion_tokens':14})
    assert any(tool['function']['name']=='propose_customer_requirements' for tool in tools)
    if 'मुझे दो हिस्से चाहिए' in text:
        assert any(item.get('role')=='user' and item.get('content')=='दो meals, sesame allergy' for item in messages[:-1])
        assert any(item.get('role')=='assistant' and item.get('content')=='Review the interpreted requirements before searching.' for item in messages[:-1])
    if 'तीन' in text:
        items=[{'field':'quantity','value':3,'evidence':'तीन','action':'replace'}]
    else:
        items=[{'field':'quantity','value':2,'evidence':'दो','action':'add'},
               {'field':'allergens','value':['sesame'],'evidence':'sesame allergy','action':'add'}]
    return ({'role':'assistant','tool_calls':[{'id':'fixture-requirements','type':'function','function':{
      'name':'propose_customer_requirements','arguments':json.dumps({'requirements':items,'clarifications':[]},ensure_ascii=False)}}]},
      {'prompt_tokens':31,'completion_tokens':12})
provider_openai_normalized.complete=synthetic_provider
genie.resilient_groq_complete=synthetic_provider
real_post=httpx.AsyncClient.post
async def local_responses(self,url,**kwargs):
    if url!='https://api.openai.com/v1/responses':
        return await real_post(self,url,**kwargs)
    body=kwargs['json']
    tools=[{'function':tool} for tool in body['tools']]
    assistant,usage=await synthetic_provider(self,None,None,body['input'],tools)
    output=[{'type':'function_call','call_id':call['id'],**call['function']}
            for call in assistant['tool_calls']]
    return httpx.Response(200,request=httpx.Request('POST',url),json={
        'status':'completed','output':output,
        'usage':{'input_tokens':usage['prompt_tokens'],'output_tokens':usage['completion_tokens']}})
httpx.AsyncClient.post=local_responses
uvicorn.run('backend.app:app',host='127.0.0.1',port=int(sys.argv[1]),access_log=False,ws='none')
'''


class MultilingualConfiguredProviderHTTPTest(unittest.TestCase):
    def assert_typed_discovery(self, customer, message):
        response = customer.post('/api/genie/chat', json={'message':message})
        self.assertEqual(response.status_code, 200, response.text)
        cards = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in response.text.split('\n\n')
                      if frame.startswith('event: recommendations\n')), None)
        self.assertIsNotNone(cards, response.text)
        self.assertTrue(cards['read_only'])
        dishes = [dish for restaurant in cards['restaurants'] for dish in restaurant['matching_dishes']]
        self.assertEqual({dish['id'] for dish in dishes}, {'ck-103'})
        self.assertTrue(all(dish['price_paise'] <= 20000 and dish['spice_level'] <= 2 and dish['jain_friendly']
                            for dish in dishes))
        self.assertEqual(customer.get('/api/genie/state').json()['cart']['items'], [])
        return cards['grounded_evidence'], dishes[0]['id']

    def finish_reviewed_order(self, customer, evidence, dish_id, restart):
        def post(path, body=None):
            response = customer.post('/api/genie/' + path, json=body)
            response.raise_for_status()
            return response.json()

        question = evidence['request_intelligence']['clarification']
        resolved = post('recommendations/clarification/quantity', {
            'context_id':evidence['context_id'], 'request_id':question['request_id'],
            'expected_revision':question['expected_revision'], 'clarification_id':question['clarification_id'],
            'quantity':2,
        })
        review = post('recommendations/requirements/review', {
            'context_id':resolved['context_id'], 'request_id':resolved['request_id'],
            'expected_revision':resolved['draft_revision'], 'expected_cart_version':resolved['cart_version'],
        })
        applied = post('proposals/apply', {'proposal_id':review['proposals'][0]['proposal_id']})
        self.assertEqual(applied['status'], 'OK')
        self.assertFalse(applied['cart']['items'])
        original = 'पहला विकल्प दो जोड़िए'
        omitted = customer.post('/api/genie/chat',json={'message':original+' अगर गरम हो'})
        omitted.raise_for_status()
        self.assertNotIn('event: compound_cart_review',omitted.text)
        self.assertFalse(customer.get('/api/genie/state').json()['cart']['items'])
        response = customer.post('/api/genie/chat',json={
            'message':original+' और Garden Millet Bowl मत जोड़िए only if under ₹400 total'})
        selection = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in response.text.split('\n\n')
                          if frame.startswith('event: compound_cart_review\n')),None)
        self.assertIsNotNone(selection,response.text)
        before_restart = selection['proposals'][0]['proposal_id']
        restart()
        self.assertEqual(post('proposals/apply', {'proposal_id':before_restart})['status'],'REJECTED')
        self.assertFalse(customer.get('/api/genie/state').json()['cart']['items'])
        response = customer.post('/api/genie/chat',json={'message':'/resume'})
        resumed = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in response.text.split('\n\n')
                        if frame.startswith('event: compound_cart_review\n')),None)
        self.assertIsNotNone(resumed,response.text)
        proposal = resumed['proposals'][0]['proposal_id']
        self.assertNotEqual(proposal,before_restart)
        invalid = customer.post('/api/genie/chat',json={'message':'Edit 1: पहला विकल्प एक जोड़िए unless cold'})
        self.assertNotIn('event: compound_cart_review',invalid.text)
        self.assertNotIn('event: compound_cart_review',customer.post('/api/genie/chat',json={'message':'/resume'}).text)
        self.assertEqual(post('proposals/apply', {'proposal_id':proposal})['status'],'REJECTED')
        restart()
        corrected = customer.post('/api/genie/chat',json={'message':'सुधार Golden Lentil Millet: पहला विकल्प एक जोड़िए'})
        named = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in corrected.text.split('\n\n')
                      if frame.startswith('event: compound_cart_review\n')),None)
        self.assertIsNotNone(named,corrected.text)
        ambiguous=customer.post('/api/genie/chat',json={'message':'Actually, पहला विकल्प एक जोड़िए'})
        self.assertIn('Which edit should change?',ambiguous.text)
        self.assertEqual(post('proposals/apply',{'proposal_id':named['proposals'][0]['proposal_id']})['status'],'REJECTED')
        restart()
        continued=customer.post('/api/genie/chat',json={'message':'1'})
        self.assertIn('event: compound_cart_review',continued.text)
        revision=customer.post('/api/genie/chat',json={
            'message':'सुधार शर्तें: कुल बजट ₹390 और अधिकतम मसाला स्तर 3 और 60 मिनट के अंदर'})
        revised = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in revision.text.split('\n\n')
                        if frame.startswith('event: compound_cart_review\n')),None)
        self.assertIsNotNone(revised,revision.text)
        self.assertTrue(revised['operations'][1]['negated'])
        applied = post('proposals/apply', {'proposal_id':revised['proposals'][0]['proposal_id']})
        self.assertEqual([(item['dish_id'],item['quantity']) for item in applied['cart']['items']], [(dish_id,1)])
        restrictions=applied['cart']['constraints']
        self.assertEqual(restrictions['budget_paise'],39000)
        self.assertEqual(restrictions['max_spice_level'],2)
        self.assertEqual(restrictions['max_eta_minutes'],60)
        self.assertIn('sesame',restrictions['request_allergens'])
        relative=customer.post('/api/genie/chat',json={'message':'one more of Golden Lentil Millet'})
        self.assertIn('to 2 portions',relative.text)
        correction = customer.post('/api/genie/chat',json={'message':'set Golden Lentil Millet to one'})
        correction.raise_for_status()
        self.assertIn('Updated', correction.text)
        checkout = customer.post('/api/genie/chat',json={'message':'चेकआउट की समीक्षा दिखाइए'})
        checkout.raise_for_status()
        review = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in checkout.text.split('\n\n')
                       if frame.startswith('event: checkout_review\n')),None)
        self.assertIsNotNone(review,checkout.text)
        self.assertEqual(review['approval'],'AWAITING_ORDER_APPROVAL')
        preview = review['preview']
        self.assertEqual(preview['preview']['items'][0]['quantity'], 1)
        self.assertIsNone(customer.get('/api/genie/state').json()['order_id'])
        placed = post('approve', {'stage':'order', 'review_id':preview['review_id']})
        self.assertEqual(placed['status'], 'OK')
        order_id = placed['order']['order_id']
        tracked = post('order/track', {'order_id':order_id})
        self.assertEqual(tracked['data']['order_id'], order_id)
        cancelled = post('order/cancel', {'order_id':order_id})
        self.assertEqual(cancelled['data']['state'], 'CANCELLED')

    def test_chat_opens_typed_search_review_and_dispatches_only_after_customer_review(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder)/'catalog.sqlite')
            make_db(db)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            base = f'http://127.0.0.1:{port}'
            env = {**os.environ, 'TWIGGY_DEV_DB': db, 'TWIGGY_MCP_URL': base+'/mcp',
                   'TWIGGY_CATALOG_SOURCE': 'independent-synthetic-v1', 'TWIGGY_PROVIDER': 'groq',
                   'GROQ_API_KEY': 'fixture-only', 'GROQ_MODEL': 'fixture-only',
                   'TWIGGY_GROQ_STREAMING': '0', 'NO_PROXY': '127.0.0.1,localhost'}
            process = subprocess.Popen([sys.executable, '-c', BOOTSTRAP, str(port)],
                                       env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base, headers={'X-Twiggy-Request': '1'},
                                  trust_env=False, timeout=20) as owner:
                    for _ in range(100):
                        if process.poll() is not None:
                            self.fail('Application exited')
                        try:
                            if owner.get('/ready').status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(.1)
                    else:
                        self.fail('Application not ready')
                    profile = {'diet': 'veg', 'allergens': ['peanut'], 'city': 'Mysuru', 'budget': 1000}
                    credentials={'username':'reviewed_chat_customer','password':'test-only-password'}
                    self.assertEqual(owner.post('/api/genie/signup',json={
                        **credentials,'profile':{**profile,'address':'Fixture',
                                                'latitude':12.296,'longitude':76.640},
                    }).status_code,202)
                    self.assertEqual(owner.post('/api/genie/login',json=credentials).status_code,200)

                    def restart():
                        nonlocal process
                        process.terminate()
                        process.wait(timeout=10)
                        owner.cookies.clear()
                        process=subprocess.Popen([sys.executable,'-c',BOOTSTRAP,str(port)],env=env,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                        for _ in range(100):
                            if process.poll() is not None:
                                self.fail('Application exited during restart')
                            try:
                                if owner.get('/ready').status_code==200:
                                    break
                            except httpx.HTTPError:
                                pass
                            time.sleep(.1)
                        else:
                            self.fail('Application did not restart')
                        self.assertEqual(owner.post('/api/genie/login',json=credentials).status_code,200)

                    def interpret(text):
                        response = owner.post('/api/genie/chat', json={'message': text})
                        self.assertEqual(response.status_code, 200, response.text)
                        for frame in response.text.split('\n\n'):
                            if frame.startswith('event: search_interpretation_review\n'):
                                return json.loads(frame.split('\ndata: ', 1)[1])
                        self.fail(response.text)

                    for text in ('दो meals, sesame allergy', 'sesame allergy; मुझे दो हिस्से चाहिए'):
                        draft = interpret(text)
                        self.assertEqual(draft['authorization'], 'NOT_GRANTED')
                        self.assertEqual({item['evidence'] for item in draft['review_items']}, {'दो', 'sesame allergy'})
                        self.assertEqual(owner.get('/api/genie/state').json()['cart']['items'], [])
                        review = {'review_id': draft['review_id'], 'food_query': 'millet',
                                  'requirements': [{'field': 'quantity', 'value': 2},
                                                   {'field': 'allergens', 'value': ['sesame']}]}
                        created = owner.post('/api/genie/multilingual/review', json=review)
                        self.assertEqual(created.status_code, 200, created.text)
                        self.assertEqual(owner.post('/api/genie/multilingual/review', json=review).status_code, 409)
                        search = owner.post(f"/api/genie/requests/{created.json()['request_id']}/resume",
                                            json={'expected_revision': 1})
                        self.assertEqual(search.status_code, 200, search.text)
                        self.assertTrue(search.json()['candidates'])
                    state = owner.get('/api/genie/state').json()
                    self.assertEqual(state['cart']['items'], [])
                    self.assertIsNone(state['order_id'])
                    def chat(text):
                        response = owner.post('/api/genie/chat', json={'message':text})
                        response.raise_for_status()
                        return response.text

                    redundant = chat('Find millet under ₹1500')
                    self.assertIn('event: recommendations\n', redundant, redundant)
                    self.assertNotIn('whole order or for each dish', redundant)
                    asked = chat('दो सौ रुपये में Jain millet दिखाइए, एलर्जी है, डिलीवरी 60 मिनट में')
                    self.assertIn('किन एलर्जन', asked, asked)
                    self.assertNotIn('event: recommendations\n', asked)
                    self.assertIn('किन एलर्जन', chat('sesame or milk'))
                    self.assertIn('कितने हिस्सों', chat('sesame'))
                    restart()
                    self.assertIn('कितने हिस्सों', chat('/resume'))
                    self.assertIn('पूरे ऑर्डर', chat('मुझे दो हिस्से चाहिए'))
                    answered = chat('हर डिश का')
                    cards = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in answered.split('\n\n')
                                  if frame.startswith('event: recommendations\n')), None)
                    self.assertIsNotNone(cards, answered)
                    values = cards['grounded_evidence']['request_requirements']['values']
                    self.assertEqual((values['quantity'], values['budget_scope'], values['request_allergens'],
                                      values['max_eta_minutes'], values['requested_diet']),
                                     (2, 'per_item', ['sesame'], 60, 'jain'))
                    self.assertNotEqual(
                        cards['grounded_evidence']['request_intelligence']['clarification']['reason'],
                        'quantity_provenance',
                    )
                    self.assertTrue(cards['read_only'])
                    self.assertEqual(owner.get('/api/genie/state').json()['cart']['items'], [])
                    evidence, dish_id = self.assert_typed_discovery(
                        owner, 'दो सौ रुपये प्रति डिश में Jain millet दिखाइए, बिना तिल, तीखापन दो तक, डिलीवरी 60 मिनट में')
                    refinement = owner.post('/api/genie/chat',json={'message':'थोड़ा कम तीखा दिखाइए'})
                    refinement.raise_for_status()
                    cards = next((json.loads(frame.split('\ndata: ',1)[1]) for frame in refinement.text.split('\n\n')
                                  if frame.startswith('event: recommendations\n')),None)
                    self.assertIsNotNone(cards,refinement.text)
                    evidence = cards['grounded_evidence']
                    retained = evidence['request_requirements']['values']
                    self.assertEqual((retained['requested_diet'],retained['request_allergens'],retained['budget_paise']),
                                     ('jain',['sesame'],20000))
                    self.assertEqual(retained['max_eta_minutes'],60)
                    revision=owner.post('/api/genie/chat',json={'message':'सुधार सुझाव: 60 मिनट के अंदर'})
                    cards=next((json.loads(frame.split('\ndata: ',1)[1]) for frame in revision.text.split('\n\n')
                                if frame.startswith('event: recommendations\n')),None)
                    self.assertIsNotNone(cards,revision.text)
                    corrected=cards['grounded_evidence']
                    self.assertNotEqual(corrected['context_id'],evidence['context_id'])
                    self.assertEqual(corrected['request_requirements']['values'],retained)
                    self.assertEqual(owner.get('/api/genie/state').json()['cart']['items'],[])
                    self.finish_reviewed_order(owner,corrected,dish_id,restart)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def test_openai_reviewed_continuation_reaches_mcp_and_enforces_owner_and_freshness(self):
        with tempfile.TemporaryDirectory() as folder:
            db=str(Path(folder)/'catalog.sqlite');make_db(db)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp',
                 'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1','TWIGGY_PROVIDER':'openai',
                 'OPENAI_API_KEY':'fixture-only','OPENAI_MODEL':'fixture-only','NO_PROXY':'127.0.0.1,localhost'}
            process=subprocess.Popen([sys.executable,'-c',BOOTSTRAP,str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','address':'Fixture','budget':1000}
            credentials=[{'username':'language_owner_fixture','password':'test-only-password'},
                         {'username':'language_other_fixture','password':'test-only-password'}]
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=30) as owner, \
                     httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=30) as other:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Application exited')
                        try:
                            if owner.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Application not ready')
                    for client,account in zip((owner,other),credentials):
                        self.assertEqual(client.post('/api/genie/signup',json={**account,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=account).status_code,200)
                    draft=owner.post('/api/genie/multilingual/interpret',json={'message':'दो meals, sesame allergy'})
                    self.assertEqual(draft.status_code,200,draft.text)
                    self.assertEqual(draft.json()['authorization'],'NOT_GRANTED')
                    review={'review_id':draft.json()['review_id'],'food_query':'millet',
                            'requirements':[{'field':'quantity','value':2},{'field':'allergens','value':['sesame']}]}
                    self.assertEqual(other.post('/api/genie/multilingual/review',json=review).status_code,409)
                    created=owner.post('/api/genie/multilingual/review',json=review)
                    self.assertEqual(created.status_code,200,created.text);request_id=created.json()['request_id']
                    follow=owner.post('/api/genie/multilingual/interpret',json={'message':'तीन करो','request_id':request_id})
                    self.assertEqual(follow.status_code,200,follow.text)
                    action={'review_id':follow.json()['review_id'],'approved_indices':[0]}
                    self.assertEqual(other.post('/api/genie/multilingual/followup-review',json=action).status_code,409)
                    changed=owner.post('/api/genie/multilingual/followup-review',json=action)
                    self.assertEqual(changed.status_code,200,changed.text)
                    values={item['field']:item['value'] for item in changed.json()['state']['requirements']}
                    self.assertEqual(values,{'quantity':3,'allergens':['sesame']})
                    self.assertFalse(changed.json()['cart_changed'])
                    search=owner.post(f'/api/genie/requests/{request_id}/resume',json={'expected_revision':2})
                    self.assertEqual(search.status_code,200,search.text)
                    self.assertEqual(search.json()['status'],'OK')
                    self.assertTrue(search.json()['candidates'])
                    self.assertEqual(owner.get('/api/genie/state').json()['cart']['items'],[])
                    self.assert_typed_discovery(owner, 'Which Jain millet choices avoid sesame, cost at most two hundred rupees each, and have heat at most two?')
                    stale=owner.post('/api/genie/multilingual/interpret',json={'message':'तीन करो','request_id':request_id})
                    self.assertEqual(stale.status_code,200,stale.text)
                    self.assertEqual(owner.post('/api/genie/cart',json={'dish_id':'ck-103','quantity':1}).json()['result']['status'],'OK')
                    self.assertEqual(owner.post('/api/genie/multilingual/followup-review',json={
                        'review_id':stale.json()['review_id'],'approved_indices':[0]}).status_code,409)
                    with sqlite3.connect(db) as sql:
                        self.assertEqual(sql.execute("SELECT count(*) FROM provider_attempts_v1 WHERE provider='openai' AND state='REPORTED' AND reported_input=31 AND reported_output=12").fetchone()[0],3)
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()


if __name__=='__main__':unittest.main()
