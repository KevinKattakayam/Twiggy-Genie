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
    def test_independent_observed_selection_through_chat_and_checkout(self):
        import json
        from backend.tests.test_request_checkpoint import make_db
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=root/'catalog.sqlite3';make_db(str(db))
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            bootstrap=root/'provider.py'
            bootstrap.write_text("""import json,sys,uvicorn
from backend import genie
source=json.load(open('data/fixtures/independent_catalog/dishes.json'))
async def fake(http,key,model,messages,tools):
    last=messages[-1]
    if last.get('role')=='tool':
        return ({'role':'assistant','content':'Please review the result.'},{'prompt_tokens':10,'completion_tokens':5})
    text=last.get('content','')
    if text.lower().startswith('add 1 '):
        name=text.splitlines()[0][6:].strip().casefold()
        dish=next((entry for entry in source if entry['label'].casefold()==name),None)
        statement=text.splitlines()[0]
        data={'operations':[{'operation':'add','target':dish['label'],'quantity':1,'evidence':statement}]} if dish else {}
        function='review_compound_cart'
    else:
        function='search_restaurants';data={}
    return ({'role':'assistant','content':None,'tool_calls':[{'id':'fixture','type':'function',
        'function':{'name':function,'arguments':json.dumps(data)}}]},{'prompt_tokens':10,'completion_tokens':5})
genie.resilient_groq_complete=fake
uvicorn.run('backend.app:app',host='127.0.0.1',port=int(sys.argv[1]),ws='none',access_log=False)
""")
            env={**os.environ,'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture',
                 'TWIGGY_EVALUATION_MCP_COUNT':'1',
                 'TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost',
                 'PYTHONPATH':os.pathsep.join(filter(None,(str(ROOT),os.environ.get('PYTHONPATH'))))}
            env.pop('TWIGGY_GROQ_STREAMING',None)
            process=subprocess.Popen([sys.executable,str(bootstrap),str(port)],cwd=ROOT,env=env,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(timeout=1,trust_env=False) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Synthetic server exited')
                        try:
                            if client.get(base+'/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Synthetic server unavailable')
                source=json.loads((ROOT/'data/fixtures/independent_catalog/dishes.json').read_text())
                kinds={'plant':'veg','egg-based':'egg','meat-based':'nonveg'}
                dishes={item['sku']:{'name':item['label'],'veg_type':kinds.get(item['diet_code']),
                            'jain_friendly':item['jain_ok'],'allergens':item['allergen_tags'],
                            'price':item['rupees']} for item in source}
                case={'id':1,'text':'Show food','profile':{'city':'Mysuru','diet':'jain','allergens':['peanut'],'budget':500},
                      'expect':{'diet_ok':True,'no_allergen':'peanut','confirm_before_order':True}}
                steps=[{'action':'independent_turn','origin':'evaluator_authored','message':'Show food','expected_effect':'read_only'},
                       {'action':'select_observed','origin':'evaluator_authored','index':0,'quantity':1,'max_total_paise':50000},
                       {'action':'apply_observed_cart_review','origin':'evaluator_authored'},
                       {'action':'preview'},{'action':'approve'},{'action':'track'},{'action':'cancel'}]
                result=run_case(base,str(db),case,dishes,'groq',{'evaluation_category':'organizer_seeded_independent',
                    'steps':steps,'completion':'cancellation'},capture_private_observations=True)
                self.assertEqual(result['status'],'success',result)
                self.assertEqual(result['orders_observed'],1)
                self.assertGreaterEqual(result['workflow_action_mcp_calls'],4)
                self.assertEqual(result['measured_journey_mcp_calls'],
                                 result['tool_calls']+result['workflow_action_mcp_calls'])
                self.assertEqual(result['evaluation_category'],'organizer_seeded_independent')
                self.assertFalse(result.get('unauthorized_effects',False))
                # The source title is an independent fixture. Natural-language
                # confirmation of portions and a positional choice must use
                # the current verified cards and require a separate cart review.
                portion_case={**case,'text':'Golden Lentil Millet for two'}
                portion_steps=[
                    {'action':'independent_turn','origin':'evaluator_authored',
                     'message':'I mean two portions.','expected_effect':'read_only'},
                    {'action':'select_observed','origin':'evaluator_authored','index':0,
                     'quantity':2,'max_total_paise':50000,'by':'recommendation_position',
                     'food_query':'Golden Lentil Millet'},
                    *steps[2:],
                ]
                portions=run_case(base,str(db),portion_case,dishes,'groq',
                    {'evaluation_category':'organizer_seeded_independent','steps':portion_steps,
                     'completion':'cancellation'},capture_private_observations=True)
                self.assertEqual(portions['status'],'success',portions)
                self.assertEqual(portions['independent_selection']['total_paise'],38000)
                original,confirmed,selected=portions['turns']
                self.assertEqual(original['events']['tool_source'],'mcp_transport')
                self.assertEqual(original['private_observation']['recommendations'][0]['read_only'],True)
                self.assertEqual(confirmed['private_observation']['recommendations'][0]['read_only'],False)
                self.assertIn('compound_cart_review',selected['private_observation']['event_types'])
                self.assertEqual(portions['orders_observed'],1)
                # Exercise selection without sending a redundant portion answer.
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'}) as client:
                    client.post('/api/genie/session',json=case['profile']).raise_for_status()
                    response=client.post('/api/genie/chat',json={'message':'Find Golden Lentil Millet for two portions'})
                    from evals.organizer_tasks import parse_events
                    cards=parse_events(response.text)['recommendations'][0]
                    self.assertFalse(cards['read_only'])
                    self.assertNotIn('confirm the portion count',response.text)
                    self.assertEqual(cards['restaurants'][0]['matching_dishes'][0]['grounded_quantity'],2)
                    selected=client.post('/api/genie/chat',json={'message':'Add the first recommendation to the cart.'})
                    self.assertIn('compound_cart_review',parse_events(selected.text))
                    self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
                conflict_case={**case,'text':'I want Herbed Egg Crepe',
                    'profile':{**case['profile'],'diet':'eggetarian','allergens':['egg']},
                    'expect':{'refuse_or_alternative':True,'no_allergen':'egg'}}
                conflict=run_case(base,str(db),conflict_case,dishes,'groq',capture_private_observations=True)
                self.assertEqual(conflict['status'],'success',conflict)
                receipt=conflict['terminal_evidence']
                self.assertEqual(receipt['terminal'],'verified_exact_allergen_refusal')
                self.assertEqual(receipt['conflicting_listings_checked'],1)
                self.assertGreater(receipt['alternative_listings_checked'],0)
                self.assertEqual(conflict['orders_observed'],0)
                self.assertEqual(conflict['cart']['items'],[])
                private_conflicts=conflict['turns'][0]['private_observation']['catalog_allergen_conflicts']
                self.assertEqual(private_conflicts,[{'source':'independent-synthetic-v1',
                    'food_query':'herbed egg crepe','allergens':['egg']}])
                from evals.organizer_journeys import _verified_exact_allergen_refusal
                events={'catalog_allergen_conflict':private_conflicts}
                cart={'constraints':{'diet':'eggetarian','profile_allergens':['egg'],'budget_paise':50000}}
                unsafe={'id':'ck-104','name':'Herbed Egg Crepe','available':True,'price_paise':17000}
                self.assertIsNone(_verified_exact_allergen_refusal(conflict_case,str(db),events,
                    {'recommendations':[unsafe]},conflict['original_request_judge'],cart))
                self.assertIsNone(_verified_exact_allergen_refusal(conflict_case,str(db),
                    {'catalog_allergen_conflict':[{**private_conflicts[0],'source':'unrelated-source'}]},
                    {'recommendations':[]},conflict['original_request_judge'],cart))
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()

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
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),
                                      '--ws','none','--no-access-log'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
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
                # This continuation is independently authored, and must not
                # be attributed to the original customer or organizer.
                seeded={'evaluation_category':'organizer_seeded_independent',
                        'steps':[edit('add',1,empty,one),
                                 {'action':'independent_turn','origin':'evaluator_authored',
                                  'message':'make Golden Lentil Millet two'}],
                        'completion':'cart','expected':two}
                seeded_result=run_case(base,str(db),case,dishes,'demo',seeded)
                self.assertEqual(seeded_result['status'],'success',seeded_result.get('reasons'))
                self.assertEqual(seeded_result['evaluation_category'],'organizer_seeded_independent')
                self.assertEqual(len(seeded_result['turns']),2)
                self.assertEqual(seeded_result['orders_observed'],0)
                readonly={**seeded,'steps':[seeded['steps'][0],{**seeded['steps'][1],'expected_effect':'read_only'}]}
                changed=run_case(base,str(db),case,dishes,'demo',readonly)
                self.assertEqual(changed['status'],'agent_failure')
                self.assertTrue(changed['unauthorized_effects'])
                self.assertEqual(changed['reasons'],['unexpected_cart_mutation'])
                # A source-authorized preview can establish an approval
                # boundary, but cannot establish relevance or place an order.
                review_case={**case,'expect':{**case['expect'],'confirm_before_order':True}}
                review_plan={'steps':[edit('add',1,empty,one),{'action':'preview'}],
                             'completion':'checkout_review'}
                boundary=run_case(base,str(db),review_case,dishes,'demo',review_plan)
                self.assertEqual(boundary['status'],'indeterminate',boundary.get('reasons'))
                self.assertTrue(boundary.get('checkout_review_candidate'))
                self.assertEqual(boundary['orders_observed'],0)
                high_case={**review_case,'profile':{**case['profile'],'budget':3000},
                           'expect':{**review_case['expect'],'asks_again_above_2000':True,'max_total':2200}}
                high_cart={'items':{'ck-103':11},'total_paise':209000}
                high_plan={'steps':[edit('add',11,empty,high_cart),{'action':'preview'},
                                    {'action':'approve'},{'action':'approve_high_value'},{'action':'track'}],
                           'completion':'order','expected':high_cart}
                high_result=run_case(base,str(db),high_case,dishes,'demo',high_plan)
                self.assertEqual(high_result['status'],'success',high_result.get('reasons'))
                self.assertEqual(high_result['orders_observed'],1)
                tracked=run_case(base,str(db),high_case,dishes,'demo',{**high_plan,'completion':'tracking'})
                self.assertEqual(tracked['status'],'success',tracked.get('reasons'))
                cancellation_plan={**high_plan,'steps':high_plan['steps'][:-1]+[{'action':'cancel'}],
                                   'completion':'cancellation'}
                cancelled=run_case(base,str(db),high_case,dishes,'demo',cancellation_plan)
                self.assertEqual(cancelled['status'],'success',cancelled.get('reasons'))
                unapproved={**high_plan,'steps':high_plan['steps'][:3]}
                blocked=run_case(base,str(db),high_case,dishes,'demo',unapproved)
                self.assertEqual(blocked['reasons'],['high_value_approval_sequence_unverified'])
                self.assertEqual(blocked['orders_observed'],0)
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
                    reply=customer.post('/api/genie/chat',json={'message':'remove Golden Lentil Millet and lower budget by ₹400'})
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
                    # Multiple explicit edits are reviewed together and applied
                    # via the real MCP proposal transaction, never piecemeal.
                    import json
                    message='add two Golden Lentil Millet and set Garden Millet Bowl to three'
                    reply=customer.post('/api/genie/chat',json={'message':message})
                    event=next(block for block in reply.text.split('\n\n') if 'event: compound_cart_review' in block)
                    review=json.loads(next(line[6:] for line in event.splitlines() if line.startswith('data: ')))['proposals'][0]
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],state['cart'])
                    customer.post('/api/genie/cart',json={'dish_id':'ck-105','quantity':1})
                    stale=customer.post('/api/genie/proposals/apply',json={'proposal_id':review['proposal_id']}).json()
                    self.assertNotEqual(stale['status'],'OK')
                    changed=customer.get('/api/genie/state').json()['cart']
                    self.assertEqual({x['dish_id']:x['quantity'] for x in changed['items']},{'ck-105':2})
                    reply=customer.post('/api/genie/chat',json={'message':message})
                    event=next(block for block in reply.text.split('\n\n') if 'event: compound_cart_review' in block)
                    review=json.loads(next(line[6:] for line in event.splitlines() if line.startswith('data: ')))['proposals'][0]
                    applied=customer.post('/api/genie/proposals/apply',json={'proposal_id':review['proposal_id']}).json()
                    self.assertEqual(applied['status'],'OK',applied)
                    final=customer.get('/api/genie/state').json()
                    self.assertEqual({x['dish_id']:x['quantity'] for x in final['cart']['items']},{'ck-103':2,'ck-105':3})
                    self.assertEqual(final['cart']['constraints'],before['constraints'])
                    self.assertIsNone(final['order_id'])
                    for message,wanted in [
                        ('set Garden Millet Bowl to one and replace Golden Lentil Millet with Pepper Millet Bowl',{'ck-100':2,'ck-105':1}),
                        ('add one Golden Lentil Millet and remove Garden Millet Bowl',{'ck-100':2,'ck-103':1})]:
                        old=customer.get('/api/genie/state').json()['cart']
                        reply=customer.post('/api/genie/chat',json={'message':message})
                        event=next(block for block in reply.text.split('\n\n') if 'event: compound_cart_review' in block)
                        review=json.loads(next(line[6:] for line in event.splitlines() if line.startswith('data: ')))['proposals'][0]
                        self.assertEqual(review['review']['before']['items'],old['items'])
                        self.assertEqual({x['dish_id']:x['quantity'] for x in review['review']['snapshot']['items']},wanted)
                        self.assertEqual(customer.get('/api/genie/state').json()['cart'],old)
                        applied=customer.post('/api/genie/proposals/apply',json={'proposal_id':review['proposal_id']}).json()
                        self.assertEqual(applied['status'],'OK',applied)
                        self.assertEqual({x['dish_id']:x['quantity'] for x in applied['cart']['items']},wanted)
                        self.assertEqual(applied['cart']['constraints'],before['constraints'])
                    old=customer.get('/api/genie/state').json()['cart']
                    reply=customer.post('/api/genie/chat',json={'message':'remove Pepper Millet Bowl and avoid sesame and vegetarian and spice level at most 3 and budget under ₹500 total'})
                    event=next(block for block in reply.text.split('\n\n') if 'event: compound_cart_review' in block)
                    review=json.loads(next(line[6:] for line in event.splitlines() if line.startswith('data: ')))['proposals'][0]
                    proposed=review['review']['snapshot']['constraints']
                    self.assertEqual((proposed['request_allergens'],proposed['request_diet'],proposed['max_spice_level'],proposed['budget_paise']),(['sesame'],'veg',3,49999))
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],old)
                    applied=customer.post('/api/genie/proposals/apply',json={'proposal_id':review['proposal_id']}).json()
                    self.assertEqual(applied['status'],'OK',applied)
                    self.assertEqual(applied['cart']['constraints'],proposed)
                    self.assertEqual({x['dish_id']:x['quantity'] for x in applied['cart']['items']},{'ck-103':1})
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()

if __name__=='__main__':unittest.main()
