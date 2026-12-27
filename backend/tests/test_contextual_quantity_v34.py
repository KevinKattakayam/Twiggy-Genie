"""Customer-authored cart references remain tied to a verified cart version."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from backend import compound_cart, genie

ROOT=Path(__file__).resolve().parents[2]


class ModelNegationGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_negated_actions_and_unreviewed_exclusions_do_not_dispatch(self):
        args=json.dumps({'dish_id':'a','quantity':1})
        with patch.object(genie,'execute_tool',new=AsyncMock(return_value={'status':'OK'})) as execute:
            for message in ("don't add Sample Meal",'mat add Sample Meal','remove mat Sample Meal'):
                result=await genie.model_tool(None,'add_to_cart',args,message,set())
                self.assertEqual(result['status'],'CLARIFY')
            execute.assert_not_awaited()
            result=await genie.model_tool(None,'add_to_cart',args,'add Sample Meal without soy',set())
            self.assertEqual(result['status'],'CLARIFY')
            execute.assert_not_awaited()


class ReferenceGuardTest(unittest.TestCase):
    def test_model_edit_reference_requires_unique_literal_and_confirmed_cart(self):
        session={'_chat_turn':2}
        cart={'cart_version':8,'items':[{'dish_id':'a','name':'Café Bowl','quantity':1},
              {'dish_id':'b','name':'Other Bowl','quantity':1}], 'total_paise':100,
              'constraints':{'diet':'veg','profile_allergens':[], 'request_allergens':[], 'budget_paise':500}}
        args=json.dumps({'dish_id':'a','quantity':1})
        genie.remember_model_cart_reference(session,'add Cafe\u0301 Bowl',args,{'status':'OK','data':cart})
        session['_chat_turn']=3
        self.assertEqual(genie.current_cart_reference(session,cart)['dish_id'],'a')
        for message, result in [('add Café Bowl and Other Bowl',{'status':'OK','data':cart}),
                                ('add Café Bowl',{'status':'UNKNOWN','data':cart}),
                                ('add another meal',{'status':'OK','data':cart})]:
            genie.remember_model_cart_reference(session,message,args,result)
            self.assertNotIn('_last_cart_reference',session)

    def test_reference_requires_immediately_previous_turn_and_same_cart(self):
        item={'dish_id':'fixture-a','name':'Sample meal','quantity':1}
        cart={'cart_version':8,'items':[item,{'dish_id':'fixture-b','name':'Other meal','quantity':1}]}
        session={'_chat_turn':3,'_last_cart_reference':{'turn':2,'cart_version':8,
                 'dish_id':'fixture-a','created_at':time.monotonic()}}
        self.assertEqual(genie.current_cart_reference(session,cart),item)
        self.assertIsNone(genie.current_cart_reference(session,{**cart,'cart_version':9}))
        self.assertIsNone(genie.current_cart_reference({**session,'_chat_turn':4},cart))
        self.assertIsNone(genie.current_cart_reference(session,{**cart,'items':cart['items'][1:]}))

    def test_model_reference_cannot_guess_among_multiple_cart_items(self):
        message='make it two and add one Garden Millet Bowl'
        items=[{'dish_id':'a','name':'Golden Lentil Millet'},{'dish_id':'b','name':'Garden Millet Bowl'}]
        draft={'operations':[{'operation':'set','target':'it','quantity':2,'evidence':'make it two'},
                             {'operation':'add','target':'Garden Millet Bowl','quantity':1,'evidence':'add one Garden Millet Bowl'}]}
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(message,draft,items)
        parsed=compound_cart.validate_model_draft(message,draft,items,referenced_dish_id='a')
        self.assertEqual(parsed.operations[0].target,'Golden Lentil Millet')
        with self.assertRaises(ValueError):compound_cart.validate_model_draft(message,draft,items,referenced_dish_id='unknown')


class ContextualQuantityHTTPTest(unittest.TestCase):
    def test_confirmed_model_add_can_be_referenced_in_a_multi_item_cart(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); database=str(root/'catalog.sqlite3')
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'; bootstrap=root/'provider.py'
            bootstrap.write_text('''import json,uvicorn\nfrom backend import genie\nasync def fake(http,key,model,messages,tools):\n if any(m.get("role")=="tool" for m in messages):return ({"role":"assistant","content":"Cart updated."},{})\n data={"dish_id":"ck-103","quantity":1}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"fixture","type":"function","function":{"name":"add_to_cart","arguments":json.dumps(data)}}]}, {})\ngenie.resilient_groq_complete=fake\nuvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only',
                 'TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            server=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as customer:
                    for _ in range(100):
                        if server.poll() is not None:self.fail('Local server exited')
                        try:
                            if customer.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Local server not ready')
                    self.assertEqual(customer.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    self.assertEqual(customer.post('/api/genie/cart',json={'dish_id':'ck-105','quantity':1}).json()['result']['status'],'OK')
                    reply=customer.post('/api/genie/chat',json={'message':'add Golden Lentil Millet'})
                    self.assertIn('event: cart',reply.text)
                    reply=customer.post('/api/genie/chat',json={'message':'make it two'})
                    self.assertIn('Updated',reply.text)
                    current=customer.get('/api/genie/state').json()['cart']
                    self.assertEqual({item['dish_id']:item['quantity'] for item in current['items']},{'ck-103':2,'ck-105':1})
                    customer.post('/api/genie/chat',json={'message':'add Golden Lentil Millet without soy'})
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],current)
                    reply=customer.post('/api/genie/chat',json={'message':"don't add Golden Lentil Millet"})
                    self.assertIn('Nothing was changed',reply.text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],current)
            finally:
                server.terminate()
                try:server.wait(timeout=10)
                except subprocess.TimeoutExpired:server.kill();server.wait()

    def test_two_item_followup_and_stale_context(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); database=str(root/'catalog.sqlite3')
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'demo','TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),
                                     '--no-access-log'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as customer:
                    for _ in range(100):
                        if server.poll() is not None:self.fail('Local server exited')
                        try:
                            if customer.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Local server not ready')
                    self.assertEqual(customer.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    for dish in ('ck-103','ck-105'):
                        self.assertEqual(customer.post('/api/genie/cart',json={'dish_id':dish,'quantity':1}).json()['result']['status'],'OK')
                    response=customer.post('/api/genie/chat',json={'message':'set Golden Lentil Millet to two'})
                    self.assertIn('Updated',response.text)
                    response=customer.post('/api/genie/chat',json={'message':'इसे तीन कर दो।'})
                    self.assertIn('Updated',response.text)
                    current=customer.get('/api/genie/state').json()['cart']
                    self.assertEqual({item['dish_id']:item['quantity'] for item in current['items']},{'ck-103':3,'ck-105':1})
                    self.assertEqual(customer.post('/api/genie/cart',json={'dish_id':'ck-105','quantity':1}).json()['result']['status'],'OK')
                    stale=customer.get('/api/genie/state').json()['cart']
                    response=customer.post('/api/genie/chat',json={'message':'make it four'})
                    self.assertIn('Which cart item',response.text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],stale)
                    self.assertIn('Updated',customer.post('/api/genie/chat',json={'message':'set Golden Lentil Millet to two'}).text)
                    self.assertEqual(customer.post('/api/genie/cart',json={'dish_id':'ck-103','operation':'remove'}).json()['result']['status'],'OK')
                    remaining=customer.get('/api/genie/state').json()['cart']
                    self.assertIn('Which cart item',customer.post('/api/genie/chat',json={'message':'make it four'}).text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],remaining)
            finally:
                server.terminate()
                try:server.wait(timeout=10)
                except subprocess.TimeoutExpired:server.kill();server.wait()

    def test_model_compound_followup_uses_same_authoritative_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); database=str(root/'catalog.sqlite3')
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'; bootstrap=root/'provider.py'
            bootstrap.write_text('''import json,uvicorn\nfrom backend import genie\nasync def fake(http,key,model,messages,tools):\n data={"operations":[{"operation":"set","target":"it","quantity":3,"evidence":"make it three"},{"operation":"add","target":"Garden Millet Bowl","quantity":1,"evidence":"add one Garden Millet Bowl"}]}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"fixture","type":"function","function":{"name":"review_compound_cart","arguments":json.dumps(data)}}]}, {})\ngenie.resilient_groq_complete=fake\nuvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only',
                 'TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            server=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as customer:
                    for _ in range(100):
                        if server.poll() is not None:self.fail('Local server exited')
                        try:
                            if customer.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Local server not ready')
                    self.assertEqual(customer.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    for dish in ('ck-103','ck-105'):
                        self.assertEqual(customer.post('/api/genie/cart',json={'dish_id':dish,'quantity':1}).json()['result']['status'],'OK')
                    self.assertIn('Updated',customer.post('/api/genie/chat',json={'message':'set Golden Lentil Millet to two'}).text)
                    before=customer.get('/api/genie/state').json()['cart']
                    reply=customer.post('/api/genie/chat',json={'message':'make it three and add one Garden Millet Bowl'})
                    block=next(part for part in reply.text.split('\n\n') if 'event: compound_cart_review' in part)
                    proposal=json.loads(next(line[6:] for line in block.splitlines() if line.startswith('data: ')))['proposals'][0]
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],before)
                    self.assertEqual({item['dish_id']:item['quantity'] for item in proposal['review']['snapshot']['items']},{'ck-103':3,'ck-105':2})
                    self.assertEqual(customer.post('/api/genie/proposals/apply',json={'proposal_id':proposal['proposal_id']}).json()['status'],'OK')
                    self.assertIsNone(customer.get('/api/genie/state').json()['order_id'])
                    self.assertIn('Updated',customer.post('/api/genie/chat',json={'message':'set Golden Lentil Millet to two'}).text)
                    self.assertEqual(customer.post('/api/genie/cart',json={'dish_id':'ck-103','operation':'remove'}).json()['result']['status'],'OK')
                    remaining=customer.get('/api/genie/state').json()['cart']
                    reply=customer.post('/api/genie/chat',json={'message':'make it three and add one Garden Millet Bowl'})
                    self.assertNotIn('event: compound_cart_review',reply.text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],remaining)
            finally:
                server.terminate()
                try:server.wait(timeout=10)
                except subprocess.TimeoutExpired:server.kill();server.wait()


if __name__=='__main__':unittest.main()
