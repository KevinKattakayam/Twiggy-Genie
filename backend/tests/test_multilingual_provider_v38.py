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
import json,sys,uvicorn
from backend import genie, provider_openai_normalized
async def synthetic_provider(http,key,model,messages,tools):
    text=messages[-1]['content']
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
uvicorn.run('backend.app:app',host='127.0.0.1',port=int(sys.argv[1]),access_log=False,ws='none')
'''


class MultilingualConfiguredProviderHTTPTest(unittest.TestCase):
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
                    self.assertEqual(owner.post('/api/genie/session', json=profile).status_code, 200)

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
