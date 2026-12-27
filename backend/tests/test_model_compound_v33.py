"""Review-only model compound interpretation and its connected customer path."""
import json
import os
from pathlib import Path
import copy
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from backend import compound_cart

ROOT=Path(__file__).resolve().parents[2]


class ModelDraftTest(unittest.TestCase):
    def setUp(self):
        self.message='make it two and add one Garden Millet Bowl'
        self.items=[{'name':'Golden Lentil Millet','quantity':1}]
        self.draft={'operations':[{'operation':'set','target':'it','quantity':2,'evidence':'make it two'},
                                  {'operation':'add','target':'Garden Millet Bowl','quantity':1,'evidence':'add one Garden Millet Bowl'}]}

    def test_reference_and_evidence_are_bound(self):
        parsed=compound_cart.validate_model_draft(self.message,self.draft,self.items)
        self.assertEqual(parsed.operations[0].target,'Golden Lentil Millet')
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(self.message,self.draft,self.items*2)
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(self.message+' and avoid sesame',self.draft,self.items)
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(self.message,{**self.draft,'operations':self.draft['operations'][:1]},self.items)
        wrong={'operations':[{**self.draft['operations'][0],'quantity':3},self.draft['operations'][1]]}
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(self.message,wrong,self.items)

    def test_targetless_portions_budget_cannot_hide_other_requirements(self):
        from backend import genie
        self.assertTrue(genie.targetless_portions_with_budget('add 2 portions, keeping the whole order under ₹500'))
        for message in ('add 2 portions, keeping the whole order under ₹500 but avoid sesame',
                        'add 2 portions, keeping the whole order under ₹500 vegan',
                        'add 2 bowls of noodles, keeping the whole order under ₹500'):
            self.assertFalse(genie.targetless_portions_with_budget(message))

    def test_contradictory_actions_and_unrepresented_words_are_rejected(self):
        text='remove Garden Millet Bowl and add one Golden Lentil Millet'
        wrong={'operations':[{'operation':'add','target':'Garden Millet Bowl','quantity':1,'evidence':'remove Garden Millet Bowl'},
                             {'operation':'add','target':'Golden Lentil Millet','quantity':1,'evidence':'add one Golden Lentil Millet'}]}
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(text,wrong,self.items)
        text='replace Golden Lentil Millet with Garden Millet Bowl and add one Golden Lentil Millet'
        wrong={'operations':[{'operation':'replace','target':'Garden Millet Bowl','replacement':'Golden Lentil Millet',
                              'evidence':'replace Golden Lentil Millet with Garden Millet Bowl'},
                             {'operation':'add','target':'Golden Lentil Millet','quantity':1,'evidence':'add one Golden Lentil Millet'}]}
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(text,wrong,self.items)
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(self.message+' for a child',self.draft,self.items)
        with self.assertRaises(ValueError):compound_cart.validate_model_draft('do not '+self.message,self.draft,self.items)

    def test_mixed_polarity_must_be_preserved_for_each_operation(self):
        add='Garden Millet Bowl एक जोड़िए'
        protect='Golden Lentil Millet मत हटाइए'
        message=f'{add} लेकिन {protect}'
        operations=[
            {'operation':'add','target':'Garden Millet Bowl','quantity':1,'evidence':add},
            {'operation':'remove','target':'Golden Lentil Millet','negated':True,'evidence':protect},
        ]
        draft=compound_cart.validate_model_draft(message,{'operations':operations},self.items)
        self.assertEqual([op.negated for op in draft.operations],[False,True])
        with self.assertRaises(ValueError):
            compound_cart.validate_model_draft(message,{'operations':operations[:1]},self.items)
        with self.assertRaises(ValueError):
            compound_cart.validate_model_draft(message,{'operations':[operations[0],{**operations[1],'negated':False}]},self.items)
        literal=compound_cart.extract('Add one Garden Millet Bowl, but do not remove Golden Lentil Millet')
        self.assertEqual([op.negated for op in literal.operations],[False,True])

    def test_code_switched_evidence_and_explicit_restriction(self):
        message='isko two set karo aur add one Garden Millet Bowl and avoid sesame'
        draft={'operations':[{'operation':'set','target':'isko','quantity':2,'evidence':'isko two set karo'},
                             {'operation':'add','target':'Garden Millet Bowl','quantity':1,'evidence':'add one Garden Millet Bowl'}],
               'requirements_evidence':'avoid sesame'}
        parsed=compound_cart.validate_model_draft(message,draft,self.items)
        self.assertEqual(parsed.operations[0].target,'Golden Lentil Millet')
        self.assertEqual(parsed.requirements.request_allergens,['sesame'])

    def test_relative_operations_validate_unicode_quantities_and_keep_uncovered_facts(self):
        first = 'Golden Lentil Millet दो घटाएँ'
        second = 'Garden Millet Bowl की मात्रा ३ बढ़ाएँ'
        message = f'{first} और {second} and within 30 minutes'
        operations = [{'operation':'decrease','target':'Golden Lentil Millet','quantity':2,'evidence':first},
                      {'operation':'increase','target':'Garden Millet Bowl','quantity':3,'evidence':second}]
        draft = {'operations':operations,'requirements_evidence':'within 30 minutes'}
        intent = compound_cart.validate_model_draft(message,draft,self.items)
        self.assertEqual([(op.operation,op.quantity) for op in intent.operations],
                         [('decrease',2),('increase',3)])
        self.assertEqual(intent.requirements.max_eta_minutes,30)
        for changed_message, changed_draft in (
            (message + ' और बिना तिल', draft),
            (message, {**draft,'operations':operations[::-1]}),
            (message, {**draft,'operations':[{**operations[0],'quantity':1},operations[1]]}),
            (message, {**draft,'operations':[{**operations[0],'operation':'increase'},operations[1]]}),
            (message.replace(second, second.replace('३','−३')),
             {**draft,'operations':[operations[0],{**operations[1],'evidence':second.replace('३','−३')}]}),
            (message.replace(first,'मत '+first), {**draft,'operations':[{**operations[0],'evidence':'मत '+first},operations[1]]}),
        ):
            with self.assertRaises(ValueError):
                compound_cart.validate_model_draft(changed_message,changed_draft,self.items)

    def test_absolute_quantity_cannot_be_applied_as_a_delta(self):
        for message, operation in (
            ('increase Golden Lentil Millet to two', 'increase'),
            ('reduce Golden Lentil Millet to two', 'decrease'),
            ('set Golden Lentil Millet by two', 'set'),
            ('add two more Golden Lentil Millet', 'add'),
        ):
            draft={'operations':[{'operation':operation,'target':'Golden Lentil Millet',
                                  'quantity':2,'evidence':message}]}
            with self.assertRaises(ValueError):
                compound_cart.validate_model_draft(message,draft,self.items)

    def test_multilingual_search_review_keeps_original_turn_and_clarification(self):
        import asyncio
        from backend import genie
        session={'uid':42,'history':[]}
        message='Find something without sesame'
        args=json.dumps({'requirements':[{'field':'allergens','value':['sesame'],
                                          'evidence':'without sesame'}]})
        async def collect(raw):
            return [item async for item in genie.chat_requirement_review(session,message,raw)]
        with patch.object(genie.proposals,'clarification_fingerprint',return_value='fingerprint'):
            events=asyncio.run(collect(args))
        self.assertTrue(any(kind=='search_interpretation_review' for kind,_ in events))
        self.assertEqual(session['history'],[{'role':'user','content':message},
            {'role':'assistant','content':'Review the interpreted requirements before searching.'}])
        events=asyncio.run(collect('{invalid'))
        self.assertEqual(events[-1][0],'text')
        self.assertEqual(session['history'][-2],{'role':'user','content':message})
        self.assertEqual(session['history'][-1]['content'],events[-1][1]['text'])
        self.assertNotIn(args,str(session['history']))


class ModelCompoundHTTPTest(unittest.TestCase):
    def test_groq_can_propose_a_complete_review_without_compound_routing_keywords(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);database=str(path/'catalog.sqlite3')
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(path/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            # A same-named dish in another city must not make the local
            # interpretation ambiguous. The test catalog is disposable.
            from backend.dev_api import connect
            with connect(database) as db:
                menu=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                other=copy.deepcopy(next(r for r in menu if any(d['id']=='ck-105' for d in r['dishes'])))
                other.update(id='unfamiliar-venue',city='Zemúna')
                other['dishes']=[d for d in other['dishes'] if d['id']=='ck-105']
                other['dishes'][0]['id']='unfamiliar-item'
                menu.append(other)
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(menu,ensure_ascii=False),))
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}';bootstrap=path/'controlled.py'
            bootstrap.write_text('''import json,uvicorn\nfrom backend import genie\nasync def fake(http,key,model,messages,tools):\n data={"operations":[{"operation":"add","target":"Golden Lentil Millet","quantity":1,"evidence":"add one Golden Lentil Millet"},{"operation":"add","target":"Garden Millet Bowl","quantity":1,"evidence":"add one Garden Millet Bowl"}]}\n current=next(item["content"] for item in reversed(messages) if item["role"]=="user")\n if "घटाएँ" in current:\n  data={"operations":[{"operation":"decrease","target":"Golden Lentil Millet","quantity":1,"evidence":"Golden Lentil Millet एक घटाएँ"},{"operation":"increase","target":"Garden Millet Bowl","quantity":2,"evidence":"Garden Millet Bowl दो बढ़ाएँ"}]}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"fixture","type":"function","function":{"name":"review_compound_cart","arguments":json.dumps(data)}}]}, {})\ngenie.resilient_groq_complete=fake\nuvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only',
                 'GROQ_MODEL':'fixture-only','NO_PROXY':'127.0.0.1,localhost','PYTHONDONTWRITEBYTECODE':'1'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Synthetic server exited')
                        try:
                            if client.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Synthetic server unavailable')
                    self.assertEqual(client.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    before=client.get('/api/genie/state').json()['cart']
                    message='add one Golden Lentil Millet aur add one Garden Millet Bowl'
                    response=client.post('/api/genie/chat',json={'message':message})
                    block=next(x for x in response.text.split('\n\n') if 'event: compound_cart_review' in x)
                    proposal=json.loads(next(line[6:] for line in block.splitlines() if line.startswith('data: ')))['proposals'][0]
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
                    self.assertEqual(client.post('/api/genie/proposals/apply',json={'proposal_id':proposal['proposal_id']}).json()['status'],'OK')
                    state=client.get('/api/genie/state').json()
                    self.assertEqual({i['dish_id']:i['quantity'] for i in state['cart']['items']},{'ck-103':1,'ck-105':1})
                    self.assertIsNone(state['order_id'])
                    rejected=client.post('/api/genie/chat',json={'message':message+' aur add one Golden Lentil Millet'})
                    self.assertNotIn('event: compound_cart_review',rejected.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
                    rejected=client.post('/api/genie/chat',json={'message':message+' without sesame'})
                    self.assertNotIn('event: compound_cart_review',rejected.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
                    self.assertIn('whole order or for each dish',client.post('/api/genie/chat',json={'message':'Under ₹500'}).text)
                    fenced=client.post('/api/genie/chat',json={'message':message})
                    self.assertIn('earlier budget',fenced.text);self.assertNotIn('event: compound_cart_review',fenced.text)
                    self.assertIn('event: budget_review',client.post('/api/genie/chat',json={'message':'total'}).text)
                    relative='Golden Lentil Millet एक घटाएँ और Garden Millet Bowl दो बढ़ाएँ'
                    reply=client.post('/api/genie/chat',json={'message':relative})
                    block=next(x for x in reply.text.split('\n\n') if 'event: compound_cart_review' in x)
                    review=json.loads(next(line[6:] for line in block.splitlines() if line.startswith('data: ')))
                    self.assertEqual(review['request_text'],relative)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
                    applied=client.post('/api/genie/proposals/apply',json={'proposal_id':review['proposals'][0]['proposal_id']})
                    self.assertEqual(applied.json()['status'],'OK')
                    latest=client.get('/api/genie/state').json()
                    self.assertEqual({item['dish_id']:item['quantity'] for item in latest['cart']['items']},{'ck-105':3})
                    self.assertIsNone(latest['order_id'])
                    rejected=client.post('/api/genie/chat',json={'message':relative+' और बिना तिल'})
                    self.assertNotIn('event: compound_cart_review',rejected.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],latest['cart'])
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()

    def test_openai_interpretation_reaches_review_and_explicit_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory);database=str(path/'catalog.sqlite3')
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(path/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}';bootstrap=path/'controlled.py'
            bootstrap.write_text('''import json,uvicorn\nfrom backend import provider_openai_normalized,genie\nfrom backend.app import app\nasync def fake(http,key,model,messages,tools):\n data={"operations":[{"operation":"set","target":"Golden Lentil Millet","quantity":2,"evidence":"Golden Lentil Millet two set karo"},{"operation":"add","target":"Garden Millet Bowl","quantity":1,"evidence":"add one Garden Millet Bowl"}]}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"fixture","type":"function","function":{"name":"review_compound_cart","arguments":json.dumps(data)}}]}, {})\nprovider_openai_normalized.complete=fake\n@app.post('/test/expire')\nasync def expire():\n for session in genie.SESSIONS.values():\n  if session.get('pending_budget'):session['pending_budget']['expires_at']=0\n return {}\napp.router.routes.insert(0,app.router.routes.pop())\nuvicorn.run(app,host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'openai','OPENAI_API_KEY':'fixture-only',
                 'OPENAI_MODEL':'fixture-only','NO_PROXY':'127.0.0.1,localhost','PYTHONDONTWRITEBYTECODE':'1'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Synthetic server exited')
                        try:
                            if client.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Synthetic server unavailable')
                    self.assertEqual(client.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    self.assertEqual(client.post('/api/genie/cart',json={'dish_id':'ck-103','quantity':1}).json()['result']['status'],'OK')
                    before=client.get('/api/genie/state').json()['cart']
                    message='Golden Lentil Millet two set karo aur add one Garden Millet Bowl'
                    response=client.post('/api/genie/chat',json={'message':message})
                    block=next(x for x in response.text.split('\n\n') if 'event: compound_cart_review' in x)
                    data=json.loads(next(line[6:] for line in block.splitlines() if line.startswith('data: ')))
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
                    proposal=data['proposals'][0]
                    self.assertEqual({i['dish_id']:i['quantity'] for i in proposal['review']['snapshot']['items']},{'ck-103':2,'ck-105':1})
                    result=client.post('/api/genie/proposals/apply',json={'proposal_id':proposal['proposal_id']}).json()
                    self.assertEqual(result['status'],'OK')
                    state=client.get('/api/genie/state').json()
                    self.assertEqual({i['dish_id']:i['quantity'] for i in state['cart']['items']},{'ck-103':2,'ck-105':1})
                    self.assertIsNone(state['order_id'])
                    omitted=client.post('/api/genie/chat',json={'message':message+' aur add one Golden Lentil Millet'})
                    self.assertNotIn('event: compound_cart_review',omitted.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
                    omitted=client.post('/api/genie/chat',json={'message':message+' and avoid sesame'})
                    self.assertNotIn('event: compound_cart_review',omitted.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
                    with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as other:
                        self.assertEqual(other.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                        self.assertIn('whole order or for each dish',other.post('/api/genie/chat',json={'message':'Under ₹300'}).text)
                        fenced=other.post('/api/genie/chat',json={'message':message})
                        self.assertIn('earlier budget',fenced.text);self.assertNotIn('event: compound_cart_review',fenced.text)
                        self.assertIn('event: budget_review',other.post('/api/genie/chat',json={'message':'total'}).text)
                        other.post('/api/genie/chat',json={'message':'Under ₹300'})
                        other.post('/test/expire')
                        expired=other.post('/api/genie/chat',json={'message':message})
                        self.assertIn('expired or the cart changed',expired.text)
                        self.assertNotIn('event: compound_cart_review',expired.text)
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()

    def test_review_then_apply_with_unfamiliar_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory); database=str(path/'catalog.sqlite3')
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(path/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}'
            bootstrap=path/'controlled.py'
            bootstrap.write_text('''import json,uvicorn\nfrom backend import genie\nasync def fake(http,key,model,messages,tools):\n data={"operations":[{"operation":"set","target":"it","quantity":2,"evidence":"make it two"},{"operation":"add","target":"Garden Millet Bowl","quantity":1,"evidence":"add one Garden Millet Bowl"}]}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"fixture","type":"function","function":{"name":"review_compound_cart","arguments":json.dumps(data)}}]}, {})\ngenie.resilient_groq_complete=fake\nuvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only',
                 'GROQ_MODEL':'fixture-only','NO_PROXY':'127.0.0.1,localhost','PYTHONDONTWRITEBYTECODE':'1'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Synthetic server exited')
                        try:
                            if client.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Synthetic server unavailable')
                    self.assertEqual(client.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    self.assertEqual(client.post('/api/genie/cart',json={'dish_id':'ck-103','quantity':1}).json()['result']['status'],'OK')
                    before=client.get('/api/genie/state').json()['cart']
                    text='make it two and add one Garden Millet Bowl'
                    # A sole cart item alone does not establish what "it"
                    # refers to. A verified, explicitly named prior turn does.
                    unbound=client.post('/api/genie/chat',json={'message':text})
                    self.assertNotIn('event: compound_cart_review',unbound.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
                    named=client.post('/api/genie/chat',json={'message':'make Golden Lentil Millet one'})
                    self.assertIn('Updated',named.text)
                    before=client.get('/api/genie/state').json()['cart']
                    response=client.post('/api/genie/chat',json={'message':text})
                    block=next(x for x in response.text.split('\n\n') if 'event: compound_cart_review' in x)
                    data=json.loads(next(line[6:] for line in block.splitlines() if line.startswith('data: ')))
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
                    proposal=data['proposals'][0]
                    self.assertEqual({i['dish_id']:i['quantity'] for i in proposal['review']['snapshot']['items']},{'ck-103':2,'ck-105':1})
                    applied=client.post('/api/genie/proposals/apply',json={'proposal_id':proposal['proposal_id']}).json()
                    self.assertEqual(applied['status'],'OK')
                    state=client.get('/api/genie/state').json()
                    self.assertEqual({i['dish_id']:i['quantity'] for i in state['cart']['items']},{'ck-103':2,'ck-105':1})
                    self.assertIsNone(state['order_id'])
                    # Omitted explicit restriction blocks a second review and mutation.
                    rejected=client.post('/api/genie/chat',json={'message':text+' and avoid sesame'})
                    self.assertNotIn('event: compound_cart_review',rejected.text)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()
