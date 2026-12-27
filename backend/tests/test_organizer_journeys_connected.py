"""Synthetic integration of the journey runner with real local Genie and MCP."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from evals.organizer_journeys import run_case

ROOT=Path(__file__).resolve().parents[2]


class ConnectedJourneyTests(unittest.TestCase):
    def test_synthetic_discovery_and_separate_observer(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=root/'catalog.sqlite3'
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',str(db),'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'demo','TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(timeout=1,trust_env=False) as client:
                    for _ in range(100):
                        if process.poll() is not None: self.fail('Local synthetic server exited')
                        try:
                            if client.get(base+'/ready').status_code==200: break
                        except httpx.HTTPError: pass
                        time.sleep(.1)
                    else:self.fail('Local synthetic server unavailable')
                case={'id':1,'text':'I want Golden Lentil Millet','profile':{'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':500},'expect':{'diet_ok':True,'no_allergen':'peanut'}}
                dishes={'ck-103':{'name':'Golden Lentil Millet','veg_type':'veg','jain_friendly':True,'allergens':[],'price':190}}
                result=run_case(base,str(db),case,dishes,'demo',{'completion':'discovery','expected':{'dish_ids':['ck-103']}})
                self.assertEqual(result['status'],'success',result.get('reasons'))
                self.assertTrue(result['task_completed'])
                self.assertGreater(result['tool_calls'],0)
                self.assertEqual(result['orders_observed'],0)
                empty={'items':{},'total_paise':0}
                one={'items':{'ck-103':1},'total_paise':19000}
                two={'items':{'ck-103':2},'total_paise':38000}
                def edit(operation,quantity,before,after):
                    return {'action':'cart_edit','operation':operation,'dish_id':'ck-103','quantity':quantity,
                            'evidence':'Golden Lentil Millet','before':before,'after':after}
                plan={'steps':[edit('add',1,empty,one),edit('set',2,one,two)],'completion':'cart',
                      'expected':{'items':{'ck-103':2},'total_paise':38000}}
                cart_result=run_case(base,str(db),case,dishes,'demo',plan)
                self.assertEqual(cart_result['status'],'success',cart_result.get('reasons'))
                self.assertEqual(cart_result['cart']['items'][0]['quantity'],2)
                removal={'steps':[edit('add',1,empty,one),edit('remove',1,one,empty)]}
                removed=run_case(base,str(db),case,dishes,'demo',removal)
                self.assertEqual(removed['cart']['items'],[])
                self.assertEqual(removed['orders_observed'],0)
                replacement_case={**case,'text':'I want Golden Lentil Millet; replace Golden Lentil Millet with Garden Millet Bowl'}
                replacement_dishes={**dishes,'ck-105':{'name':'Garden Millet Bowl','veg_type':'veg','jain_friendly':False,'allergens':[],'price':175}}
                changed={'items':{'ck-105':1},'total_paise':17500}
                replacement={'action':'replace_review','target_id':'ck-103','replacement_id':'ck-105',
                             'target_evidence':'Golden Lentil Millet','replacement_evidence':'Garden Millet Bowl',
                             'before':one,'after':changed}
                journey=run_case(base,str(db),replacement_case,replacement_dishes,'demo',
                    {'steps':[edit('add',1,empty,one),replacement],'completion':'cart','expected':changed})
                self.assertEqual(journey['status'],'success',journey.get('reasons'))
                import hashlib
                self.assertEqual(journey['cart']['items'][0]['dish_id_sha256'],hashlib.sha256(b'ck-105').hexdigest())
                self.assertEqual(journey['orders_observed'],0)
                # Exercise customer-authored partial and whole-item removals
                # through the real Genie HTTP -> MCP -> SQLite path.
                with httpx.Client(base_url=base, headers={'X-Twiggy-Request':'1'}, trust_env=False, timeout=20) as customer:
                    session=customer.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000})
                    self.assertEqual(session.status_code,200,session.text)
                    for dish,quantity in [('ck-103',3),('ck-105',1)]:
                        response=customer.post('/api/genie/cart',json={'dish_id':dish,'quantity':quantity})
                        self.assertEqual(response.json()['result']['status'],'OK',response.text)
                    before=customer.get('/api/genie/state').json()['cart']
                    reply=customer.post('/api/genie/chat',json={'message':'remove two portions of Golden Lentil Millet'})
                    self.assertIn('Updated',reply.text)
                    after=customer.get('/api/genie/state').json()['cart']
                    self.assertEqual({x['dish_id']:x['quantity'] for x in after['items']},{'ck-103':1,'ck-105':1})
                    self.assertEqual(after['constraints'],before['constraints'])
                    reply=customer.post('/api/genie/chat',json={'message':'ek aur Golden Lentil Millet'})
                    self.assertIn('Updated',reply.text)
                    reply=customer.post('/api/genie/chat',json={'message':'ek kam Golden Lentil Millet'})
                    self.assertIn('Updated',reply.text)
                    after=customer.get('/api/genie/state').json()['cart']
                    self.assertEqual({x['dish_id']:x['quantity'] for x in after['items']},{'ck-103':1,'ck-105':1})
                    reply=customer.post('/api/genie/chat',json={'message':'make Golden Lentil Millet two and remove Garden Millet Bowl'})
                    self.assertIn('each cart change separately',reply.text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart']['items'],after['items'])
                    reply=customer.post('/api/genie/chat',json={'message':'remove Golden Lentil Millet and set budget under ₹400 total'})
                    self.assertIn('each cart change separately',reply.text)
                    self.assertNotIn('event: budget_review',reply.text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],after)
                    reply=customer.post('/api/genie/chat',json={'message':'remove two portions of Golden Lentil Millet'})
                    self.assertIn('more than the current quantity',reply.text)
                    self.assertEqual(customer.get('/api/genie/state').json()['cart']['items'],after['items'])
                    reply=customer.post('/api/genie/chat',json={'message':'remove Golden Lentil Millet from my cart'})
                    self.assertIn('Removed',reply.text)
                    state=customer.get('/api/genie/state').json()
                    self.assertEqual({x['dish_id']:x['quantity'] for x in state['cart']['items']},{'ck-105':1})
                    self.assertEqual(state['cart']['constraints'],before['constraints'])
                    self.assertIsNone(state['order_id'])
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()

if __name__=='__main__':unittest.main()
