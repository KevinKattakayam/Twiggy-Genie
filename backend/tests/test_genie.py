"""Browser-facing application calls the real HTTP MCP server with a scripted provider."""
import asyncio
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import sqlite3
from hashlib import sha256
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import httpx
from backend import genie
from backend.genie import execute_tool

class GenieTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); cls.db=str(Path(cls.tmp.name)/'genie.sqlite3')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
        cls.url=f'http://127.0.0.1:{port}'
        cls.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env={**os.environ,'TWIGGY_DEV_DB':cls.db,'TWIGGY_MCP_URL':cls.url+'/mcp','TWIGGY_PROVIDER':'demo'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if httpx.get(cls.url+'/health',timeout=.3).status_code==200: break
            except httpx.HTTPError: time.sleep(.05)
        else: raise RuntimeError('Server failed to start')

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(timeout=10); cls.tmp.cleanup()

    def make_client(self, budget=500):
        c=httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'})
        result=c.post('/api/genie/session',json={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':budget})
        self.assertEqual(result.status_code,200,result.text)
        self.assertNotIn('token',result.text)
        self.assertIn('HttpOnly',result.headers['set-cookie'])
        return c

    def post(self,c,path,body=None):
        if path == 'approve' and 'review_id' not in body:
            current = c.get('/api/genie/state').json().get('preview')
            if current:
                body = {**body, 'review_id':current['review_id']}
        r=c.post('/api/genie/'+path,json=body or {})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    def test_demo_quantity_word_edits_and_out_of_range_preserve_cart(self):
        with closing(self.make_client(budget=2000)) as c:
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d1'})['result']['status'], 'OK')
            for word, expected in [('four', 4), ('five', 5)]:
                response = c.post('/api/genie/chat', json={'message':f'Please change the paneer to {word}'})
                self.assertEqual(response.status_code, 200)
                state = c.get('/api/genie/state').json()
                self.assertEqual(state['cart']['items'][0]['quantity'], expected)
                self.assertIsNone(state['order_id'])
            response = c.post('/api/genie/chat', json={'message':'Please change the paneer to 21'})
            self.assertIn('between one and twenty', response.text)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'][0]['quantity'], 5)

    def test_applied_chat_requirements_keep_cart_for_reviewed_repair(self):
        from backend.dev_api import connect
        with closing(self.make_client(budget=1000)) as customer, closing(self.make_client()) as other:
            with connect(self.db) as db:
                owner=db.execute('SELECT max(id)-1 FROM users').fetchone()[0]
                db.execute('INSERT OR REPLACE INTO delivery_points VALUES(?,?,?)',(owner,18.52,73.856))
            def review(message):
                response=customer.post('/api/genie/chat',json={'message':message})
                response.raise_for_status()
                return next((json.loads(frame.split('\ndata: ',1)[1])['proposals'][0] for frame in response.text.split('\n\n')
                             if frame.startswith('event: order_requirements_review\n')),None)
            self.post(customer,'cart',{'dish_id':'d1'})
            self.post(customer,'cart',{'dish_id':'d4'})
            initial=review('Update my order requirements to budget ₹550 total and avoid sesame and within 90 minutes')
            self.assertEqual(self.post(customer,'proposals/apply',{'proposal_id':initial['proposal_id']})['status'],'OK')
            preview=self.post(customer,'preview')['preview']['review_id']
            change=review('सुधार शर्तें: कुल बजट ₹850 और शाकाहारी और बिना दूध और 60 मिनट के अंदर')
            self.assertIsNotNone(change)
            self.assertEqual(self.post(other,'proposals/apply',{'proposal_id':change['proposal_id']})['status'],'REJECTED')
            self.assertEqual(self.post(customer,'approve',{'stage':'order','review_id':preview})['status'],'REJECTED')
            applied=self.post(customer,'proposals/apply',{'proposal_id':change['proposal_id']})['cart']
            self.assertFalse(applied['checkout_ready'])
            self.assertEqual({i['dish_id']:i['quantity'] for i in applied['items']},{'d1':1,'d4':1})
            self.assertEqual(applied['constraints']['budget_paise'],85000)
            self.assertEqual(applied['constraints']['max_eta_minutes'],60)
            self.assertEqual(set(applied['constraints']['request_allergens']),{'milk','sesame'})
            self.assertIsNone(review('Revise requirements: allow peanut'))
            withdrawal=review('badlav shartein: ab allow karo sesame')
            self.assertIsNotNone(withdrawal)
            cart=self.post(customer,'proposals/apply',{'proposal_id':withdrawal['proposal_id']})['cart']
            self.assertEqual(cart['constraints']['request_allergens'],['milk'])
            self.assertEqual(cart['constraints']['profile_allergens'],['peanut'])
            self.assertEqual(self.post(customer,'preview')['status'],'REJECTED')
            choices=self.post(customer,'repair-choices')
            repair=self.post(customer,'proposals',{'kind':'repair','slots':[['d4'],['d4']],
                'expected_cart_version':choices['cart_version']})['proposals'][0]
            repaired=self.post(customer,'proposals/apply',{'proposal_id':repair['proposal_id']})['cart']
            self.assertEqual([(item['dish_id'],item['quantity']) for item in repaired['items']],[('d4',2)])
            message='Revise requirements: set Jain dal rice to one and budget ₹700 total'
            response=customer.post('/api/genie/chat',json={'message':message})
            frame=next(f for f in response.text.split('\n\n') if f.startswith('event: compound_cart_review\n'))
            proposal=json.loads(frame.split('\ndata: ',1)[1])['proposals'][0]
            self.assertEqual(self.post(customer,'preview')['status'],'REJECTED')
            cart=self.post(customer,'proposals/apply',{'proposal_id':proposal['proposal_id']})['cart']
            self.assertEqual([(item['dish_id'],item['quantity']) for item in cart['items']],[('d4',1)])
            self.assertEqual(cart['constraints']['budget_paise'],70000)
            self.assertEqual(cart['constraints']['request_allergens'],['milk'])
            self.assertEqual(self.post(customer,'preview')['status'],'OK')

    def test_conditional_legacy_quantity_does_not_mutate_even_with_unique_target(self):
        with closing(self.make_client(budget=1000)) as customer:
            self.post(customer,'cart',{'dish_id':'d1'})
            before=customer.get('/api/genie/state').json()['cart']
            for message in ('one more of paneer only if it is hot','set paneer when delivered to two',
                            'remove one portion of paneer if below ₹10','do not change paneer to two'):
                response=customer.post('/api/genie/chat',json={'message':message})
                response.raise_for_status()
                self.assertEqual(customer.get('/api/genie/state').json()['cart'],before)
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                catalog=json.loads(original)
                dish=next(dish for venue in catalog for dish in venue['dishes'] if dish['id']=='d1')
                dish['name']='Paneer when hot'
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            try:
                before=customer.get('/api/genie/state').json()['cart']
                response=customer.post('/api/genie/chat',json={'message':'one more of Paneer when hot'})
                self.assertIn('clarify',response.text.lower())
                self.assertEqual(customer.get('/api/genie/state').json()['cart'],before)
                self.assertIn('Which cart item',customer.post('/api/genie/chat',json={'message':'make it two'}).text)
                answer=customer.post('/api/genie/chat',json={'message':'Paneer when hot'})
                self.assertIn('Which cart item',answer.text)
                self.assertEqual(customer.get('/api/genie/state').json()['cart'],before)
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))

    def test_repair_choices_survive_unavailable_cart_item_and_are_version_bound(self):
        with closing(self.make_client(budget=1000)) as c, closing(self.make_client()) as other:
            self.assertEqual(self.post(c,'cart',{'dish_id':'d1'})['result']['status'], 'OK')
            self.assertEqual(self.post(c,'cart',{'dish_id':'d4'})['result']['status'], 'OK')
            preview = self.post(c, 'preview')
            self.assertEqual(preview['status'], 'OK')
            with sqlite3.connect(self.db) as db:
                original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                catalog = json.loads(original)
                next(d for r in catalog for d in r['dishes'] if d['id'] == 'd1')['available'] = False
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
            try:
                choices = self.post(c, 'repair-choices')
                self.assertEqual(choices['status'], 'OK')
                self.assertEqual({x['id'] for x in choices['choices']}, {'d4'})
                self.assertEqual({x['dish_id']:x['quantity'] for x in choices['items']}, {'d1':1,'d4':1})
                slots = [['d1','d4'], ['d4']]
                review = self.post(c, 'proposals', {'kind':'repair', 'slots':slots,
                    'expected_cart_version':choices['cart_version']})
                self.assertEqual(review['status'], 'FEASIBLE')
                p = review['proposals'][0]
                self.assertEqual([(x['dish_id'],x['quantity']) for x in p['review']['snapshot']['items']], [('d4',2)])
                self.assertEqual(p['review']['repair_evidence'][0]['shared_words'], ['rice'])
                self.assertEqual(p['review']['repair_evidence'][0]['unit_price_change_paise'], -4900)
                self.assertEqual(self.post(other,'proposals/apply',{'proposal_id':p['proposal_id']})['status'], 'REJECTED')
                with sqlite3.connect(self.db) as db:
                    changed_price = json.loads(json.dumps(catalog))
                    next(d for r in changed_price for d in r['dishes'] if d['id'] == 'd4')['price_paise'] = 20100
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(changed_price),))
                self.assertEqual(self.post(c,'proposals/apply',{'proposal_id':p['proposal_id']})['status'], 'REJECTED')
                self.assertEqual({x['dish_id']:x['quantity'] for x in c.get('/api/genie/state').json()['cart']['items']}, {'d1':1,'d4':1})
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
                review = self.post(c, 'proposals', {'kind':'repair', 'slots':slots,
                    'expected_cart_version':choices['cart_version']})
                p = review['proposals'][0]
                self.assertEqual(self.post(c,'proposals/apply',{'proposal_id':p['proposal_id']})['status'], 'OK')
                self.assertEqual([(x['dish_id'],x['quantity']) for x in c.get('/api/genie/state').json()['cart']['items']], [('d4',2)])
                self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':preview['preview']['review_id']})['status'], 'REJECTED')
                stale = c.post('/api/genie/proposals', json={'kind':'repair','slots':slots,
                    'expected_cart_version':choices['cart_version']})
                self.assertEqual(stale.status_code, 422)
                self.assertIn('Cart changed', stale.json()['detail'])
                self.assertEqual(c.get('/api/genie/state').json()['order_id'], None)
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))

    def test_no_match_with_missing_price_reports_unknown_over_http(self):
        with closing(self.make_client(150)) as c:
            with sqlite3.connect(self.db) as db:
                original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                catalog = json.loads(original)
                next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['price_paise'] = None
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
            try:
                c.post('/api/genie/chat', json={'message':'find paneer'}).raise_for_status()
                result = self.post(c, 'proposals', {'kind':'alternatives'})
                self.assertEqual(result['status'], 'UNKNOWN')
                self.assertEqual(result['proposals'], [])
                self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))

    def test_price_increase_repair_review_uses_current_listings(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d1'})['result']['status'], 'OK')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            old_preview = self.post(c, 'preview')['preview']['review_id']
            with sqlite3.connect(self.db) as db:
                original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                catalog = json.loads(original)
                next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['price_paise'] = 32000
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
            try:
                cart = c.get('/api/genie/state').json()['cart']
                self.assertFalse(cart['checkout_ready'])
                self.assertIn('budget', cart['review_reason'].lower())
                self.assertEqual(cart['listed_subtotal_paise'], 52000)
                self.assertIsNone(cart['total_paise'])
                choices = self.post(c, 'repair-choices')
                self.assertEqual(choices['status'], 'OK')
                review = self.post(c, 'proposals', {'kind':'repair', 'slots':[['d1','d4'], ['d4']],
                                  'expected_cart_version':choices['cart_version']})['proposals'][0]
                self.assertEqual(review['review']['before']['listed_subtotal_paise'], 52000)
                self.assertEqual(review['review']['snapshot']['total_paise'], 40000)
                self.assertEqual(self.post(other, 'proposals/apply', {'proposal_id':review['proposal_id']})['status'], 'REJECTED')
                self.assertEqual(self.post(c, 'approve', {'stage':'order','review_id':old_preview})['status'], 'REJECTED')
                self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':review['proposal_id']})['status'], 'OK')
                state = c.get('/api/genie/state').json()
                self.assertEqual([(i['dish_id'], i['quantity']) for i in state['cart']['items']], [('d4',2)])
                self.assertIsNone(state['order_id'])
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))

    def test_cart_settlement_fences_late_edit_without_claiming_its_outcome(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            initial = c.get('/api/genie/state').json()
            self.assertNotEqual(initial['cart_scope'], other.get('/api/genie/state').json()['cart_scope'])
            version = initial['cart']['cart_version']
            settled = self.post(c, 'cart/settle', {'cart_scope':initial['cart_scope']})
            self.assertEqual(settled['status'], 'OK')
            self.assertIn('individual outcome is unknown', settled['message'])
            self.assertEqual(settled['cart']['items'], [])
            self.assertEqual(settled['cart']['cart_version'], version + 1)
            late = self.post(c, 'cart', {'dish_id':'d4', 'quantity':1, 'expected_cart_version':version})
            self.assertEqual(late['result']['status'], 'REJECTED')
            self.assertEqual(late['cart']['items'], [])
            self.assertEqual(other.get('/api/genie/state').json()['cart']['cart_version'], 0)
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4', 'expected_cart_version':version+1})['result']['status'], 'OK')
            preview = self.post(c, 'preview')
            self.assertEqual(preview['status'], 'OK')
            observed = self.post(c, 'cart/settle', {'cart_scope':initial['cart_scope']})
            self.assertEqual([(i['dish_id'],i['quantity']) for i in observed['cart']['items']], [('d4',1)])
            self.assertIn('outcome is unknown', observed['message'])
            self.assertEqual(self.post(c, 'approve', {'stage':'order','review_id':preview['preview']['review_id']})['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'cart/settle', {'cart_scope':initial['cart_scope']})['status'], 'OK')
            self.assertEqual(other.post('/api/genie/cart/settle', json={'cart_scope':initial['cart_scope']}).status_code, 409)
            bad = other.post('/api/genie/cart', json={'dish_id':'d4', 'expected_cart_version':0, 'cart_scope':initial['cart_scope']})
            self.assertEqual(bad.status_code, 409)
            self.assertEqual(other.get('/api/genie/state').json()['cart']['items'], [])

    def test_other_tab_edit_is_observed_but_not_attributed(self):
        with closing(self.make_client()) as first, closing(httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'})) as second:
            second.cookies.update(first.cookies)
            before = first.get('/api/genie/state').json()
            self.assertEqual(before['cart_scope'], second.get('/api/genie/state').json()['cart_scope'])
            self.assertEqual(self.post(second, 'cart', {'dish_id':'d4','expected_cart_version':before['cart']['cart_version']})['result']['status'], 'OK')
            observed = self.post(first, 'cart/settle', {'cart_scope':before['cart_scope']})
            self.assertEqual(observed['status'], 'OK')
            self.assertEqual([(i['dish_id'],i['quantity']) for i in observed['cart']['items']], [('d4',1)])
            self.assertIn('individual outcome is unknown', observed['message'])

    def test_mcp_chat_and_order_approval(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            stream=c.post('/api/genie/chat',json={'message':'show me food'}).text
            self.assertIn('event: tool_completed',stream); self.assertIn('event: recommendations',stream); self.assertIn('Jain dal rice',stream)
            self.assertNotIn('confirmation_id',stream); self.assertNotIn('Bearer ',stream)
            self.assertEqual(self.post(c,'approve',{'stage':'order'})['status'],'REJECTED')
            self.assertEqual(self.post(c,'cart',{'dish_id':'d4','quantity':1})['result']['status'],'OK')
            self.assertEqual(self.post(other,'approve',{'stage':'order'})['status'],'REJECTED')
            self.assertEqual(other.get('/api/genie/state').json()['cart']['items'],[])
            stream=c.post('/api/genie/chat',json={'message':'Make it two'}).text
            self.assertIn('Updated Jain dal rice to 2 portions.',stream)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['total_paise'],40000)
            preview=self.post(c,'preview'); self.assertEqual(preview['status'],'OK'); self.assertNotIn('confirmation_id',str(preview))
            c.post('/api/genie/chat',json={'message':'yes'})
            self.assertEqual(self.post(c,'approve',{'stage':'order'})['status'],'REJECTED')
            self.post(c,'preview')
            placed=self.post(c,'approve',{'stage':'order'}); self.assertEqual(placed['approval'],'ORDER_PLACED')
            self.assertEqual(self.post(c,'approve',{'stage':'order'})['status'],'REJECTED')
            self.assertEqual(self.post(c,'order/track',{'order_id':placed['order']['order_id']})['data']['state'],'PLACED')
            self.assertEqual(self.post(other,'order/track',{'order_id':placed['order']['order_id']})['status'],'REJECTED')
            self.assertEqual(self.post(c,'order/cancel',{'order_id':placed['order']['order_id']})['data']['state'],'CANCELLED')
            events = c.get('/api/genie/order/events', params={'order_id':placed['order']['order_id']})
            self.assertEqual(events.status_code, 200)
            self.assertIn('"state": "CANCELLED"', events.text)
            self.assertNotIn('"snapshot"', events.text)
            self.assertEqual(other.get('/api/genie/order/events', params={'order_id':placed['order']['order_id']}).status_code, 404)

    def test_authenticated_selective_recompute_never_revives_stale_reference(self):
        from evals.organizer_tasks import parse_events
        with closing(self.make_client(budget=200)) as client, closing(self.make_client()) as other:
            response=client.post('/api/genie/chat',json={'message':'show food'})
            self.assertEqual(response.status_code,200)
            events=parse_events(response.text)
            evidence=events['recommendations'][0]['grounded_evidence']
            self.assertEqual(len([x for x in evidence['candidates'] if x['status']=='VERIFIED']),1)
            context=evidence['context_id']
            first=client.post('/api/genie/recommendations/recompute',json={'context_id':context})
            self.assertEqual(first.status_code,200,first.text)
            self.assertEqual(first.json()['operational_recomputation']['recomputed'],1)
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                catalog=json.loads(original)
                unrelated=next(d for r in catalog for d in r['dishes'] if d['id']=='d1')
                unrelated['price_paise']+=100
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            try:
                current=client.post('/api/genie/recommendations/recompute',json={'context_id':context})
                self.assertEqual(current.status_code,200,current.text)
                result=current.json()
                self.assertEqual(result['status'],'STALE')
                self.assertEqual(result['operational_recomputation']['reused'],1)
                self.assertEqual(result['authorization'],'NOT_GRANTED')
                self.assertTrue(result['decisions'][0]['actionable_reference_stale'])
                self.assertFalse(result['decisions'][0]['read_only_reusable'])
                self.assertEqual(other.post('/api/genie/recommendations/recompute',json={'context_id':context}).status_code,409)
                self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
                self.assertIsNone(client.get('/api/genie/state').json()['order_id'])
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))

    def test_authenticated_multi_candidate_revision_recompute(self):
        from evals.organizer_tasks import parse_events
        from backend import catalog_revision
        with closing(self.make_client(budget=500)) as client, closing(self.make_client()) as other:
            response=client.post('/api/genie/chat',json={'message':'show food'})
            evidence=parse_events(response.text)['recommendations'][0]['grounded_evidence']
            context=evidence['context_id']
            candidates=[x['candidate_id'] for x in evidence['candidates'] if x['status']=='VERIFIED']
            self.assertGreaterEqual(len(candidates),2)
            first=self.post(client,'recommendations/recompute',{'context_id':context})
            self.assertEqual(first['operational_recomputation']['recomputed'],len(candidates))
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                before=catalog_revision.current(db)
                menu=json.loads(original)
                next(d for r in menu for d in r['dishes'] if d['id']==candidates[0])['price_paise']+=1
                db.execute('BEGIN IMMEDIATE')
                changed=catalog_revision.replace_catalog(db,menu)
            try:
                self.assertEqual(changed['completeness'],'complete')
                self.assertEqual(changed['binding']['revision'],before['revision']+1)
                result=self.post(client,'recommendations/recompute',{'context_id':context})
                self.assertEqual(result['status'],'STALE')
                self.assertEqual(result['operational_recomputation']['recomputed'],1)
                self.assertEqual(result['operational_recomputation']['reused'],len(candidates)-1)
                self.assertEqual(result['authorization'],'NOT_GRANTED')
                self.assertEqual(other.post('/api/genie/recommendations/recompute',json={'context_id':context}).status_code,409)
                self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=?',(original,))

    def test_resumed_request_applies_numeric_spice_before_candidate_limit(self):
        from evals.organizer_tasks import parse_events
        with sqlite3.connect(self.db) as db:
            original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            catalog=json.loads(original)
            dish=next(d for r in catalog for d in r['dishes'] if d['id']=='d4')
            dish['spice_level']=4
            lower=[{**dish,'id':f'low-{i}','name':f'Rice option {i}','spice_level':1} for i in range(21)]
            catalog[0]['dishes']=lower+catalog[0]['dishes']
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        try:
            with closing(self.make_client(budget=1000)) as client, closing(self.make_client()) as other:
                initial=client.get('/api/genie/state').json()['cart']
                response=client.post('/api/genie/chat',json={'message':'find vegetarian rice without soy'})
                evidence=parse_events(response.text)['recommendations'][0]['grounded_evidence']
                request_id=evidence['request_id']; revision=evidence['draft_revision']
                change={'expected_revision':revision,'edits':[{'operation':'add','field':'min_spice_level','value':3},
                                                               {'operation':'replace','field':'quantity','value':2}]}
                self.assertEqual(other.post('/api/genie/requests/'+request_id+'/refine',json=change).status_code,409)
                revised=self.post(client,'requests/'+request_id+'/refine',change)
                self.assertFalse(revised['cart_changed'])
                resumed=self.post(client,'requests/'+request_id+'/resume',{'expected_revision':revised['revision']})
                self.assertEqual(resumed['status'],'OK')
                candidate=next(d for d in resumed['candidates'] if d['candidate_id']=='d4')
                self.assertIn(candidate['status'],('VERIFIED','CONDITIONAL'))
                self.assertEqual(candidate['request_constraint_evidence']['numeric_spice'],'met')
                self.assertTrue(resumed['read_only'])
                self.assertEqual(client.get('/api/genie/state').json()['cart'],initial)
                self.assertIsNone(client.get('/api/genie/state').json()['order_id'])
                requirement_review=self.post(client,'recommendations/requirements/review',{
                    'context_id':resumed['context_id'],'request_id':resumed['request_id'],
                    'expected_revision':resumed['draft_revision'],'expected_cart_version':resumed['cart_version']})
                self.assertEqual(client.get('/api/genie/state').json()['cart'],initial)
                approved=self.post(client,'proposals/apply',{'proposal_id':requirement_review['proposals'][0]['proposal_id']})
                self.assertEqual(approved['status'],'OK')
                self.assertEqual(approved['cart']['items'],[])
                self.assertEqual(approved['cart']['constraints']['min_spice_level'],3)
                self.assertIn('soy',approved['cart']['constraints']['request_allergens'])
                current=approved['continuation']['grounded_evidence']
                self.assertEqual(current['status'],'OK')
                selection=self.post(client,'recommendations/selection/review',{
                    'context_id':current['context_id'],'candidate_id':'d4','quantity':2,
                    'expected_cart_version':current['cart_version']})
                self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
                token=selection['proposals'][0]['proposal_id']
                self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':token})['status'],'OK')
                self.assertEqual([(x['dish_id'],x['quantity']) for x in client.get('/api/genie/state').json()['cart']['items']],[('d4',2)])
                self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':token})['status'],'REJECTED')
                self.assertIsNone(client.get('/api/genie/state').json()['order_id'])
        finally:
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))

    def test_resumed_draft_supports_existing_diet_choices_without_weakening_profile(self):
        from evals.organizer_tasks import parse_events
        for diet in ('eggetarian','nonveg'):
            with self.subTest(diet=diet), closing(self.make_client(budget=1000)) as client:
                before=client.get('/api/genie/state').json()['cart']
                response=client.post('/api/genie/chat',json={'message':'find vegetarian rice without soy'})
                evidence=parse_events(response.text)['recommendations'][0]['grounded_evidence']
                request_id=evidence['request_id']
                change={'expected_revision':evidence['draft_revision'],
                        'edits':[{'operation':'replace','field':'diet','value':diet}]}
                revised=self.post(client,'requests/'+request_id+'/refine',change)
                resumed=self.post(client,'requests/'+request_id+'/resume',{'expected_revision':revised['revision']})
                self.assertEqual(resumed['status'],'OK')
                self.assertTrue(resumed['read_only'])
                self.assertTrue(all(row.get('kind')=='veg' for row in resumed['candidates']
                                    if row['status'] in ('VERIFIED','CONDITIONAL')))
                self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
                self.assertIsNone(client.get('/api/genie/state').json()['order_id'])

    def test_city_comparison_through_conversation_preserves_cart(self):
        from evals.organizer_tasks import parse_events
        from backend import catalog_revision
        with closing(self.make_client(budget=1000)) as client:
            before=client.get('/api/genie/state').json()['cart']
            first=client.post('/api/genie/chat',json={'message':'Compare dishes in my city.'})
            self.assertEqual(first.status_code,200)
            result=parse_events(first.text)['city_recommendations'][0]
            self.assertEqual(result['authorization'],'NOT_GRANTED')
            self.assertGreater(result['execution']['discovered'],1)
            second=client.post('/api/genie/chat',json={'message':'Check food in my city'})
            again=parse_events(second.text)['city_recommendations'][0]
            self.assertEqual(again['execution']['reused'],result['execution']['discovered'])
            self.assertEqual(again['ranking'],result['ranking'])
            self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                menu=json.loads(original)
                next(d for r in menu for d in r['dishes'] if d['id']=='d4')['price_paise']+=100
                db.execute('BEGIN IMMEDIATE');catalog_revision.replace_catalog(db,menu)
            try:
                response=client.post('/api/genie/chat',json={'message':'Compare dishes in my city.'})
                changed=parse_events(response.text)['city_recommendations'][0]
                self.assertEqual(changed['execution']['recomputed'],1)
                self.assertEqual(changed['execution']['reused'],result['execution']['discovered']-1)
                self.assertEqual(changed['authorization'],'NOT_GRANTED')
                self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=?',(original,))

    def test_city_comparison_does_not_discard_existing_meal_plan(self):
        from evals.organizer_tasks import parse_events
        with closing(self.make_client(budget=1000)) as client:
            self.post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':2})
            before=client.get('/api/genie/meal-intent').json()
            result=client.post('/api/genie/chat',json={'message':'Compare dishes in my city.'})
            self.assertEqual(result.status_code,200)
            self.assertNotIn('city_recommendations',parse_events(result.text))
            self.assertEqual(client.post('/api/genie/recommendations/city-recompute',json={}).status_code,409)
            self.assertEqual(client.get('/api/genie/meal-intent').json(),before)

    def test_city_comparison_accepts_natural_unqualified_requests(self):
        from evals.organizer_tasks import parse_events
        with closing(self.make_client(budget=1000)) as client:
            before = client.get('/api/genie/state').json()['cart']
            for message in ('Please compare dishes in my city',
                            'Can you rank the food in my city?',
                            'Show me the options in my city, please'):
                with self.subTest(message=message):
                    events = parse_events(client.post('/api/genie/chat', json={'message':message}).text)
                    result = events['city_recommendations'][0]
                    self.assertEqual(result['authorization'], 'NOT_GRANTED')
                    self.assertGreater(result['execution']['discovered'], 1)
                    self.assertEqual(client.get('/api/genie/state').json()['cart'], before)
            events = parse_events(client.post('/api/genie/chat', json={'message':'Compare dishes in my city under ₹300'}).text)
            self.assertNotIn('city_recommendations', events)
            self.assertEqual(client.get('/api/genie/state').json()['cart'], before)

    def test_city_review_requires_owner_freshness_and_explicit_approval(self):
        from backend import catalog_revision
        with closing(self.make_client(budget=1000)) as client, closing(self.make_client()) as other:
            state=lambda:client.get('/api/genie/state').json()
            comparison=self.post(client,'recommendations/city-recompute',{'quantity':2})
            candidate=comparison['ranking'][0];version=state()['cart']['cart_version']
            request={'selection_reference':comparison['selection_reference'],'candidate_id':candidate,'expected_cart_version':version}
            self.assertEqual(other.post('/api/genie/recommendations/city-selection/context',json=request).status_code,409)
            self.assertEqual(client.post('/api/genie/recommendations/city-selection/context',
                json={**request,'candidate_id':'not-in-the-comparison'}).status_code,409)
            context=self.post(client,'recommendations/city-selection/context',request)
            self.assertEqual(context['authorization'],'NOT_GRANTED')
            self.assertEqual(self.post(client,'recommendations/city-selection/context',request)['context_id'],context['context_id'])
            review=self.post(client,'recommendations/selection/review',{'context_id':context['context_id'],
                'candidate_id':candidate,'quantity':2,'expected_cart_version':version})
            proposal=review['proposals'][0]['proposal_id']
            self.assertEqual(state()['cart']['items'],[])
            applied=self.post(client,'proposals/apply',{'proposal_id':proposal})
            self.assertEqual(applied['status'],'OK')
            self.assertEqual([(i['dish_id'],i['quantity']) for i in state()['cart']['items']],[(candidate,2)])
            self.assertIsNone(state()['order_id'])
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':proposal})['status'],'REJECTED')

    def test_city_reference_rejects_a_new_meal_plan(self):
        with closing(self.make_client(budget=1000)) as client:
            comparison=self.post(client,'recommendations/city-recompute',{})
            state=client.get('/api/genie/state').json()
            request={'selection_reference':comparison['selection_reference'],'candidate_id':comparison['ranking'][0],
                     'expected_cart_version':state['cart']['cart_version']}
            self.post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            self.assertEqual(client.post('/api/genie/recommendations/city-selection/context',json=request).status_code,409)
            self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])

    def test_city_reference_rejects_change_and_revert_and_extra_budget_is_read_only(self):
        from backend import catalog_revision
        with closing(self.make_client(budget=1000)) as client:
            state=lambda:client.get('/api/genie/state').json()
            limited=self.post(client,'recommendations/city-recompute',{'budget_paise':50000})
            self.assertIsNone(limited['selection_reference'])
            comparison=self.post(client,'recommendations/city-recompute',{})
            candidate=comparison['ranking'][0]
            request={'selection_reference':comparison['selection_reference'],'candidate_id':candidate,
                     'expected_cart_version':state()['cart']['cart_version']}
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                menu=json.loads(original);next(d for r in menu for d in r['dishes'] if d['id']==candidate)['price_paise']+=100
                db.execute('BEGIN IMMEDIATE');catalog_revision.replace_catalog(db,menu)
                catalog_revision.replace_catalog(db,json.loads(original))
            self.assertEqual(client.post('/api/genie/recommendations/city-selection/context',json=request).status_code,409)
            self.assertEqual(state()['cart']['items'],[])
            fresh=self.post(client,'recommendations/city-recompute',{})
            request.update(selection_reference=fresh['selection_reference'],candidate_id=fresh['ranking'][0])
            self.assertEqual(self.post(client,'recommendations/city-selection/context',request)['status'],'OK')

    def test_city_stale_review_can_be_replaced_with_fresh_review(self):
        from backend import catalog_revision
        with closing(self.make_client(budget=1000)) as client:
            state=lambda:client.get('/api/genie/state').json()
            comparison=self.post(client,'recommendations/city-recompute',{})
            candidate=comparison['ranking'][0];version=state()['cart']['cart_version']
            request={'selection_reference':comparison['selection_reference'],'candidate_id':candidate,'expected_cart_version':version}
            context=self.post(client,'recommendations/city-selection/context',request)
            review_request={'context_id':context['context_id'],'candidate_id':candidate,'quantity':1,'expected_cart_version':version}
            old=self.post(client,'recommendations/selection/review',review_request)['proposals'][0]['proposal_id']
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                menu=json.loads(original);next(d for r in menu for d in r['dishes'] if d['id']==candidate)['price_paise']+=100
                db.execute('BEGIN IMMEDIATE');catalog_revision.replace_catalog(db,menu)
                catalog_revision.replace_catalog(db,json.loads(original))
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':old})['status'],'REJECTED')
            self.assertEqual(state()['cart']['items'],[])
            fresh=self.post(client,'recommendations/city-recompute',{})
            request.update(selection_reference=fresh['selection_reference'],candidate_id=fresh['ranking'][0])
            context=self.post(client,'recommendations/city-selection/context',request)
            review_request.update(context_id=context['context_id'],candidate_id=request['candidate_id'])
            new=self.post(client,'recommendations/selection/review',review_request)['proposals'][0]['proposal_id']
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':new})['status'],'OK')
            self.assertEqual([(i['dish_id'],i['quantity']) for i in state()['cart']['items']],[(request['candidate_id'],1)])
            self.assertIsNone(state()['order_id'])

    def test_city_review_on_large_pool_rechecks_then_applies_once(self):
        from backend import catalog_revision
        with closing(self.make_client(budget=1000)) as client:
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                menu=json.loads(original);template=next(d for r in menu for d in r['dishes'] if d['id']=='d4')
                for index in range(24):
                    dish=dict(template,id='large-choice-%02d'%index,price_paise=1000+index)
                    menu[0]['dishes'].append(dish)
                db.execute('BEGIN IMMEDIATE');catalog_revision.replace_catalog(db,menu)
            try:
                state=lambda:client.get('/api/genie/state').json()
                result=self.post(client,'recommendations/city-recompute',{})
                self.assertEqual(result['scope'],'complete_city_listings_full_recompute')
                self.assertEqual(result['execution']['reused'],0)
                self.assertEqual(result['ranking'][0],'large-choice-00')
                version=state()['cart']['cart_version'];candidate=result['ranking'][0]
                context=self.post(client,'recommendations/city-selection/context',{'selection_reference':result['selection_reference'],
                    'candidate_id':candidate,'expected_cart_version':version})
                review=self.post(client,'recommendations/selection/review',{'context_id':context['context_id'],
                    'candidate_id':candidate,'quantity':1,'expected_cart_version':version})
                self.assertEqual(state()['cart']['items'],[])
                proposal=review['proposals'][0]['proposal_id']
                self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':proposal})['status'],'OK')
                self.assertEqual([(i['dish_id'],i['quantity']) for i in state()['cart']['items']],[(candidate,1)])
                self.assertIsNone(state()['order_id'])
            finally:
                with sqlite3.connect(self.db) as db:db.execute('UPDATE development_catalog SET restaurants=?',(original,))

    def test_connected_city_graph_discovery_and_ranking(self):
        from backend import catalog_revision
        with closing(self.make_client(budget=1000)) as client, closing(self.make_client()) as other:
            page=client.get('/')
            self.assertEqual(page.status_code,200)
            self.assertIn('id="city-check-form"',page.text)
            initial=self.post(client,'recommendations/city-recompute',{})
            self.assertEqual(initial['authorization'],'NOT_GRANTED')
            self.assertEqual(initial['city'],'Pune')
            self.assertEqual(initial['quantity'],1)
            self.assertEqual(set(initial['listings']),{entry['candidate_id'] for entry in initial['candidates']})
            for listing in initial['listings'].values():
                self.assertTrue(listing['dish_name'])
                self.assertTrue(listing['restaurant_name'])
            total=initial['execution']['discovered']
            self.assertEqual(initial['authorization'],'NOT_GRANTED');self.assertGreater(total,1)
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                menu=json.loads(original);clone=next(d for r in menu for d in r['dishes'] if d['id']=='d4').copy()
                clone.update(id='synthetic-low-city',price_paise=1000)
                menu[0]['dishes'].append(clone)
                db.execute('BEGIN IMMEDIATE');changed=catalog_revision.replace_catalog(db,menu)
            try:
                current=self.post(client,'recommendations/city-recompute',{})
                self.assertEqual(current['execution']['discovered'],total+1)
                self.assertEqual(current['execution']['reused'],total)
                self.assertEqual(current['execution']['recomputed'],1)
                self.assertEqual(current['ranking'][0],'synthetic-low-city')
                self.assertGreater(current['execution']['transitively_affected_nodes'],0)
                changed_requirements=self.post(client,'recommendations/city-recompute',{'quantity':2,'budget_paise':30000})
                self.assertEqual(changed_requirements['execution']['reused'],0)
                self.assertTrue(changed_requirements['execution']['ranking_rebuilt'])
                stranger=self.post(other,'recommendations/city-recompute',{})
                self.assertEqual(stranger['execution']['reused'],0)
                self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
                self.assertIsNone(client.get('/api/genie/state').json()['order_id'])
                print('synthetic city graph revision',changed['binding'],'initial',total,'recomputed',current['execution']['recomputed'],'reused',current['execution']['reused'])
            finally:
                with sqlite3.connect(self.db) as db:db.execute('UPDATE development_catalog SET restaurants=?',(original,))

    def test_connected_recommendation_selection_reversal(self):
        from evals.organizer_tasks import parse_events
        with closing(self.make_client(budget=1000)) as client:
            response=client.post('/api/genie/chat',json={'message':'find vegetarian Jain dal rice without soy'})
            self.assertEqual(response.status_code,200)
            evidence=parse_events(response.text)['recommendations'][0]['grounded_evidence']
            question=evidence['request_intelligence']['clarification']
            checked=self.post(client,'recommendations/clarification/quantity',{'context_id':evidence['context_id'],
                'request_id':evidence['request_id'],'expected_revision':evidence['draft_revision'],
                'clarification_id':question['clarification_id'],'quantity':1})
            requirements=self.post(client,'recommendations/requirements/review',{'context_id':checked['context_id'],
                'request_id':checked['request_id'],'expected_revision':checked['draft_revision'],'expected_cart_version':checked['cart_version']})
            checked=self.post(client,'proposals/apply',{'proposal_id':requirements['proposals'][0]['proposal_id']})['continuation']['grounded_evidence']
            candidate=next(x for x in checked['candidates'] if x['candidate_id']=='d4')
            self.assertEqual(candidate['status'],'VERIFIED')
            selection={'context_id':checked['context_id'],'candidate_id':'d4','quantity':1,'expected_cart_version':checked['cart_version']}
            old=self.post(client,'recommendations/selection/review',selection)['proposals'][0]['proposal_id']
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                generation,revision=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                changed=json.loads(original);next(d for r in changed for d in r['dishes'] if d['id']=='d4')['price_paise']+=1
                db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(changed),))
                db.execute('UPDATE development_catalog SET restaurants=?',(original,))
                after=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                self.assertEqual(after,(generation,revision+2))
                print('synthetic recommendation reversal',generation,revision,after[1])
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':old})['status'],'REJECTED')
            self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
            fresh=self.post(client,'requests/'+checked['request_id']+'/resume',{'expected_revision':checked['draft_revision']})
            self.assertEqual(fresh['status'],'OK')
            review=self.post(client,'recommendations/selection/review',{'context_id':fresh['context_id'],'candidate_id':'d4',
                'quantity':1,'expected_cart_version':fresh['cart_version']})
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':review['proposals'][0]['proposal_id']})['status'],'OK')
            self.assertEqual([(x['dish_id'],x['quantity']) for x in client.get('/api/genie/state').json()['cart']['items']],[('d4',1)])

    def test_connected_scenario_types_are_hypothetical_and_non_mutating(self):
        with closing(self.make_client(budget=1000)) as client:
            self.post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            before=client.get('/api/genie/state').json()
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
            catalog=json.loads(original)
            restaurant=next(r['id'] for r in catalog if any(d['id']=='d4' for d in r['dishes']))
            base={'expected_revision':1,'candidates':{'meal':['d1','d4']},'assignment':{'meal':'d4'}}
            scenarios=[{'type':'DISH_UNAVAILABLE','dish_id':'d4'},
                       {'type':'DISH_PRICE_INCREASE','dish_id':'d4','increase_paise':1000},
                       {'type':'RESTAURANT_UNAVAILABLE','restaurant_id':restaurant}]
            statuses=[]
            for scenario in scenarios:
                result=self.post(client,'meal-intent/repairability',{**base,'scenarios':[scenario]})
                self.assertFalse(result['actionable'])
                outcome=result['scenarios'][0]
                self.assertEqual(outcome['scenario'],scenario['type'])
                self.assertTrue(outcome['hypothetical'])
                statuses.append(outcome['status'])
                self.assertEqual(client.get('/api/genie/state').json()['cart'],before['cart'])
            comparison={'expected_revision':1,'candidates':{'meal':['d1','d4']},
                        'assignments':[{'meal':'d1'},{'meal':'d4'}],'scenarios':scenarios}
            compared=self.post(client,'meal-intent/repairability/compare',comparison)
            self.assertFalse(compared['actionable'])
            self.assertEqual(compared['ranking_status'],'INCOMPARABLE_OR_INCOMPLETE')
            self.assertEqual([b['initial_subtotal_paise'] for b in compared['baskets']],[24900,20000])
            self.assertEqual([len(b['scenarios']) for b in compared['baskets']],[3,3])
            self.assertEqual([[item['status'] for item in b['scenarios']] for b in compared['baskets']],
                [['NO_REPAIR_NEEDED','NO_REPAIR_NEEDED','NO_VERIFIED_REPAIR'],
                 ['VERIFIED_REPAIR','NO_REPAIR_NEEDED','NO_VERIFIED_REPAIR']])
            self.assertEqual(compared['baskets'][1]['scenarios'][1]['food_subtotal_delta_paise'],1000)
            self.assertFalse(compared['baskets'][0]['scenarios'][0]['applies_to_basket'])
            self.assertTrue(compared['baskets'][1]['scenarios'][0]['applies_to_basket'])
            duplicate={**comparison,'scenarios':[scenarios[0],scenarios[0]]}
            self.assertEqual(client.post('/api/genie/meal-intent/repairability/compare',json=duplicate).status_code,409)
            self.assertEqual(client.get('/api/genie/state').json()['cart'],before['cart'])
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0],original)
            self.assertIsNone(client.get('/api/genie/state').json()['order_id'])
            print('synthetic scenario outcomes',statuses)

    def test_connected_allocation_evidence_recovery_is_owner_scoped_and_non_authorizing(self):
        with closing(self.make_client(budget=1000)) as client, closing(self.make_client()) as other:
            before=client.get('/api/genie/state').json()
            self.post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            self.post(other,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            before_receipt=client.get('/api/genie/state').json()['cart']
            created=self.post(client,'meal-intent/receipt',{'expected_revision':1,'assignment':{'meal':'d4'}})
            identity=created['receipt_id']
            self.assertEqual(len(identity),64)
            response=client.get('/api/genie/meal-intent/receipt/'+identity)
            self.assertEqual(response.status_code,200,response.text)
            recovered=response.json()
            self.assertEqual(recovered['verification']['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
            self.assertEqual(recovered['verification']['freshness'],'CURRENT')
            self.assertEqual(recovered['verification']['authenticity'],'NOT_ESTABLISHED')
            self.assertEqual(recovered['verification']['authorization'],'NOT_GRANTED')
            self.assertEqual(other.get('/api/genie/meal-intent/receipt/'+identity).status_code,404)
            self.assertEqual(client.get('/api/genie/state').json()['cart'],before_receipt)
            self.post(client,'meal-intent',{'expected_revision':1,'operation':'set_quantity','slot_id':'meal','quantity':2})
            before_stale_read=client.get('/api/genie/state').json()['cart']
            self.assertEqual(client.get('/api/genie/meal-intent/receipt/'+identity).json()['verification']['freshness'],'STALE')
            after=client.get('/api/genie/state').json()
            self.assertEqual(after['cart'],before_stale_read)
            self.assertEqual(after['cart']['items'],before['cart']['items'])
            self.assertIsNone(after['order_id'])

    def test_connected_allocation_repair_and_checkout_reversal(self):
        with closing(self.make_client(budget=1000)) as client:
            def state():return client.get('/api/genie/state').json()
            def reverse_price(dish_id):
                with sqlite3.connect(self.db) as db:
                    original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                    generation,revision=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                    changed=json.loads(original)
                    next(d for r in changed for d in r['dishes'] if d['id']==dish_id)['price_paise']+=1
                    db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(changed),))
                    db.execute('UPDATE development_catalog SET restaurants=?',(original,))
                    after=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                    self.assertEqual(after,(generation,revision+2))
                    self.assertEqual(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0],original)
                    print('synthetic reversal',generation,revision,after[1],dish_id)
            self.post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            cart_version=state()['cart']['cart_version']
            allocation_request={'kind':'meal_allocation','meal_revision':1,'expected_cart_version':cart_version,'meal_assignment':{'meal':'d4'}}
            old=self.post(client,'proposals',allocation_request)['proposals'][0]['proposal_id']
            reverse_price('d4')
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':old})['status'],'REJECTED')
            self.assertEqual(state()['cart']['items'],[])
            fresh=self.post(client,'proposals',allocation_request)['proposals'][0]['proposal_id']
            self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':fresh})['status'],'OK')
            self.assertEqual([(x['dish_id'],x['quantity']) for x in state()['cart']['items']],[('d4',1)])
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
                menu=json.loads(original);next(d for r in menu for d in r['dishes'] if d['id']=='d4')['available']=False
                db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(menu),))
            try:
                version=state()['cart']['cart_version']
                repair_request={'kind':'meal_repair','meal_revision':1,'expected_cart_version':version,'meal_candidates':{'meal':['d1','d4']}}
                old_repair=self.post(client,'proposals',repair_request)['proposals'][0]['proposal_id']
                reverse_price('d1')
                self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':old_repair})['status'],'REJECTED')
                self.assertEqual([(x['dish_id'],x['quantity']) for x in state()['cart']['items']],[('d4',1)])
                fresh_repair=self.post(client,'proposals',repair_request)['proposals'][0]['proposal_id']
                self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':fresh_repair})['status'],'OK')
                self.assertEqual([(x['dish_id'],x['quantity']) for x in state()['cart']['items']],[('d1',1)])
                preview=self.post(client,'preview');self.assertEqual(preview['status'],'OK')
                reverse_price('d1')
                self.assertEqual(self.post(client,'approve',{'stage':'order','review_id':preview['preview']['review_id']})['status'],'REJECTED')
                self.assertIsNone(state()['order_id'])
                # The accepted allocation requires a fresh review after reversal.
                version=state()['cart']['cart_version']
                renewed=self.post(client,'proposals',{'kind':'meal_allocation','meal_revision':1,'expected_cart_version':version,'meal_assignment':{'meal':'d1'}})['proposals'][0]['proposal_id']
                self.assertEqual(self.post(client,'proposals/apply',{'proposal_id':renewed})['status'],'OK')
                next_preview=self.post(client,'preview');self.assertEqual(next_preview['status'],'OK')
                self.assertEqual(self.post(client,'approve',{'stage':'order','review_id':next_preview['preview']['review_id']})['status'],'OK')
                with sqlite3.connect(self.db) as db:self.assertGreaterEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            finally:
                with sqlite3.connect(self.db) as db:db.execute('UPDATE development_catalog SET restaurants=?',(original,))

    def test_grounded_recommendations_keep_one_compatible_structured_event(self):
        from evals.organizer_tasks import parse_events
        with closing(self.make_client()) as client:
            response=client.post('/api/genie/chat',json={'message':'show food'})
            events=parse_events(response.text)
            self.assertEqual(len(events.get('recommendations',[])),1)
            self.assertFalse(events.get('grounded_recommendations'))
            result=events['recommendations'][0]
            evidence=result['grounded_evidence']
            self.assertEqual(evidence['schema_version'],'recommendation_evidence_v1')
            verified={x['candidate_id']:x for x in evidence['candidates'] if x['status']=='VERIFIED'}
            dishes=[d for r in result['restaurants'] for d in r['matching_dishes']]
            self.assertTrue(dishes)
            self.assertEqual({d['id'] for d in dishes},set(verified))
            for dish in dishes:
                row=verified[dish['id']]
                self.assertEqual(dish['price_paise'],row['unit_price_paise'])
                self.assertEqual(dish['recommendation_context'],evidence['context_id'])
                self.assertEqual(dish['constraint_evidence'],row['constraint_evidence'])
                self.assertTrue(any('cannot rule out kitchen cross-contact' in check for check in dish['eligibility_checks']))
            self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])

    def test_budget_controls_use_mcp_and_invalidate_preview(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            version = c.get('/api/genie/state').json()['cart']['cart_version']
            result = self.post(c, 'budgets', {'budget_paise':30000, 'per_item_budget_paise':20000,
                                             'expected_cart_version':version})
            self.assertEqual(result['status'], 'FEASIBLE')
            proposal = result['proposals'][0]['proposal_id']
            self.assertIsNone(c.get('/api/genie/state').json()['cart']['constraints']['per_item_budget_paise'])
            self.assertEqual(self.post(other, 'proposals/apply', {'proposal_id':proposal})['status'], 'REJECTED')
            result = self.post(c, 'proposals/apply', {'proposal_id':proposal})
            self.assertEqual(result['status'], 'OK')
            self.assertEqual(result['cart']['constraints']['per_item_budget_paise'], 20000)
            self.assertIsNone(other.get('/api/genie/state').json()['cart']['constraints']['per_item_budget_paise'])
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4', 'quantity':2})['result']['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            preview = self.post(c, 'preview')
            self.assertEqual(preview['status'], 'OK')
            version = c.get('/api/genie/state').json()['cart']['cart_version']
            result = self.post(c, 'budgets', {'budget_paise':50000, 'expected_cart_version':version})
            self.assertEqual(result['status'], 'FEASIBLE')
            result = self.post(c, 'proposals/apply', {'proposal_id':result['proposals'][0]['proposal_id']})
            self.assertEqual(result['status'], 'OK')
            self.assertEqual(self.post(c, 'approve', {'stage':'order', 'review_id':preview['preview']['review_id']})['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d1'})['result']['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4', 'quantity':2, 'operation':'set'})['result']['status'], 'OK')

    def test_numeric_spice_review_http_route_preserves_bounds_until_explicit_apply(self):
        with closing(self.make_client()) as c:
            before = c.get('/api/genie/state').json()['cart']
            self.assertIsNone(before['constraints']['min_spice_level'])
            review = self.post(c, 'proposals', {'kind':'spice', 'min_spice_level':4, 'max_spice_level':5})
            self.assertEqual(review['status'], 'FEASIBLE')
            proposal = review['proposals'][0]
            after = proposal['review']['snapshot']['constraints']
            self.assertEqual((after['min_spice_level'], after['max_spice_level']), (4, 5))
            unchanged = c.get('/api/genie/state').json()['cart']
            self.assertIsNone(unchanged['constraints']['min_spice_level'])
            self.assertEqual(unchanged['items'], [])
            applied = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
            self.assertEqual(applied['status'], 'OK')
            self.assertEqual((applied['cart']['constraints']['min_spice_level'],
                              applied['cart']['constraints']['max_spice_level']), (4, 5))
            self.assertEqual(applied['cart']['items'], [])

    def test_budget_review_decline_stale_and_unrelated_yes(self):
        with closing(self.make_client()) as c:
            def review():
                version = c.get('/api/genie/state').json()['cart']['cart_version']
                result = self.post(c, 'budgets', {'per_item_budget_paise':30000, 'expected_cart_version':version})
                return result['proposals'][0]['proposal_id']
            first = review()
            self.assertEqual(self.post(c, 'proposals/decline', {'proposal_id':first})['status'], 'OK')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':first})['status'], 'REJECTED')
            stale = review()
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':stale})['status'], 'REJECTED')
            self.assertIsNone(c.get('/api/genie/state').json()['cart']['constraints']['per_item_budget_paise'])
            unrelated = review()
            c.post('/api/genie/chat', json={'message':'yes'})
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':unrelated})['status'], 'REJECTED')
            state = c.get('/api/genie/state').json()
            self.assertEqual([item['quantity'] for item in state['cart']['items']], [1])
            self.assertIsNone(state['order_id'])

    def test_conversational_budget_review_requires_exact_ui_action(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            def ask(message):
                stream = c.post('/api/genie/chat', json={'message':message}).text
                for frame in stream.split('\n\n'):
                    if frame.startswith('event: budget_review\n'):
                        return json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
                return stream
            initial = c.get('/api/genie/state').json()['cart']
            first = ask('Keep the total under ₹300.')
            self.assertEqual(first['review']['snapshot']['constraints']['budget_paise'], 29999)
            self.assertEqual(first['review']['intent']['source'], 'user_text')
            self.assertEqual(c.get('/api/genie/state').json()['cart'], initial)
            self.assertEqual(self.post(other, 'proposals/apply', {'proposal_id':first['proposal_id']})['status'], 'REJECTED')
            accepted = self.post(c, 'proposals/apply', {'proposal_id':first['proposal_id']})
            self.assertEqual(accepted['cart']['constraints']['budget_paise'], 29999)
            self.assertEqual(accepted['cart']['items'], [])
            self.assertIn('direction does not match', ask('Lower the total to ₹600'))
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':first['proposal_id']})['status'], 'REJECTED')
            per = ask('Each dish should be at most ₹200.')
            self.assertEqual(per['review']['snapshot']['constraints']['per_item_budget_paise'], 20000)
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':per['proposal_id']})['status'], 'OK')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4','quantity':2})['result']['status'], 'REJECTED')
            both = ask('₹200 each, but ₹500 for everything.')
            self.assertEqual(both['review']['snapshot']['constraints']['budget_paise'], 50000)
            self.assertEqual(both['review']['snapshot']['constraints']['per_item_budget_paise'], 20000)
            self.assertEqual(self.post(c, 'proposals/decline', {'proposal_id':both['proposal_id']})['status'], 'OK')
            ambiguous = ask('Keep it under ₹300')
            self.assertIn('whole order or for each dish', ambiguous)
            stale = ask('Make the total limit ₹600')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':stale['proposal_id']})['status'], 'REJECTED')
            pending = ask('Make the total limit ₹600')
            c.post('/api/genie/chat', json={'message':'yes'})
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':pending['proposal_id']})['status'], 'REJECTED')
            state = c.get('/api/genie/state').json()
            self.assertEqual(state['cart']['constraints']['budget_paise'], 29999)
            self.assertEqual(state['cart']['constraints']['per_item_budget_paise'], 20000)
            self.assertEqual(state['cart']['items'][0]['quantity'], 1)
            self.assertIsNone(state['order_id'])

    def test_compound_discovery_clarification_filters_real_mcp_results(self):
        from evals.organizer_tasks import parse_events
        with sqlite3.connect(self.db) as db:
            original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            catalog=json.loads(original)
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    dish['spice_level']=4
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        try:
            cases=(
                ('Find a spicy vegetarian meal in Pune under 250 rupees without milk.',
                 'Spice levels 4 or 5, with a total budget of ₹250, in Pune.'),
                ('Find spicy Jain food without milk under ₹245.',
                 'Spice level 3 to 4 and a total budget of ₹240, one portion.'),
            )
            for initial,reply in cases:
                with self.subTest(initial=initial),closing(self.make_client()) as c:
                    baseline=c.get('/api/genie/state').json()['cart']
                    first=c.post('/api/genie/chat',json={'message':initial})
                    self.assertIn('whole order or for each dish',first.text)
                    final=c.post('/api/genie/chat',json={'message':reply})
                    events=parse_events(final.text)
                    self.assertIn('recommendations',events,events.get('text'))
                    cards=events['recommendations'][0]
                    self.assertTrue(cards['read_only'])
                    choices=[dish for restaurant in cards['restaurants'] for dish in restaurant['matching_dishes']]
                    self.assertEqual({dish['id'] for dish in choices},{'d4'})
                    self.assertTrue(any(e['tool']=='search_restaurants' for e in events['mcp_completed']))
                    state=c.get('/api/genie/state').json()
                    self.assertEqual(state['cart'],baseline)
                    self.assertIsNone(state['order_id'])
        finally:
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))

    def test_budget_scope_followup_and_mixed_request_over_http(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            def ask(client, text):
                stream = client.post('/api/genie/chat', json={'message':text}).text
                for frame in stream.split('\n\n'):
                    if frame.startswith('event: budget_review\n'):
                        return stream, json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
                return stream, None
            initial = c.get('/api/genie/state').json()['cart']
            stream, proposal = ask(c, 'Under ₹300')
            self.assertIn('whole order or for each dish', stream)
            self.assertIsNone(proposal)
            self.assertIsNone(ask(other, 'total')[1])
            _, proposal = ask(c, 'total')
            self.assertEqual(proposal['review']['snapshot']['constraints']['budget_paise'], 29999)
            self.assertEqual(c.get('/api/genie/state').json()['cart'], initial)
            self.assertEqual(self.post(other, 'proposals/apply', {'proposal_id':proposal['proposal_id']})['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})['status'], 'OK')
            ask(c, 'Keep it under ₹201')
            _, proposal = ask(c, 'per dish')
            self.assertEqual(proposal['review']['snapshot']['constraints']['per_item_budget_paise'], 20099)
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})['status'], 'OK')
            ask(c, 'under ₹400')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            stream, proposal = ask(c, 'total')
            self.assertIsNone(proposal)
            self.assertIn('changed', stream)
            ask(c, 'under ₹300')
            self.assertIn('cancelled', ask(c, 'cancel')[0])
            self.assertIsNone(ask(c, 'total')[1])
            ask(c, 'under ₹300')
            ask(c, 'yes')
            self.assertIsNone(ask(c, 'total')[1])
            ask(c, 'under ₹300')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d2'})['result']['status'], 'REJECTED')
            stream, proposal = ask(c, 'total')
            self.assertIsNone(proposal)
            self.assertIn('activity changed', stream)
            ask(c, 'under ₹300')
            self.assertEqual(self.post(c, 'preview')['status'], 'REJECTED')
            self.assertIn('cancelled', ask(c, 'cancel')[0])
            self.assertEqual(self.post(c, 'preview')['status'], 'OK')
            self.assertIsNone(ask(c, 'total')[1])
            stream, proposal = ask(c, 'increase it by ₹50')
            self.assertIsNone(proposal)
            self.assertIn('exact budget amount and scope', stream)
            self.assertIsNone(ask(c, 'total')[1])
            cart = c.get('/api/genie/state').json()['cart']
            self.assertEqual((cart['constraints']['budget_paise'], cart['constraints']['per_item_budget_paise']), (29999, 20099))
            self.assertEqual([item['quantity'] for item in cart['items']], [1])
        with closing(self.make_client()) as c:
            stream, proposal = ask(c, 'vegetarian paneer under ₹300 total')
            self.assertIn('If approved, I will search', stream)
            self.assertEqual(proposal['review']['snapshot']['constraints']['budget_paise'], 29999)
            self.assertEqual(proposal['review']['food_continuation']['food_query'], 'paneer')
            self.assertEqual(proposal['review']['food_continuation']['requested_diet'], 'veg')
            result = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
            self.assertEqual(result['cart']['items'], [])
            self.assertEqual(result['continuation']['status'], 'OK')
            self.assertEqual([d['id'] for r in result['continuation']['data']['restaurants'] for d in r['matching_dishes']], ['d1'])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])
            stream, proposal = ask(c, 'add 2 portions, keeping the whole order under ₹500')
            self.assertIn('clarify the dish and any restrictions', stream)
            self.assertIsNone(proposal)
            unchanged=c.get('/api/genie/state').json()['cart']
            self.assertEqual(unchanged['constraints']['budget_paise'],29999)
            self.assertEqual(unchanged['items'], [])
            stream, proposal = ask(c, 'paneer from sample spice kitchen, ₹200 per dish and ₹500 total')
            self.assertIn('If approved, I will search', stream)
            self.assertEqual((proposal['review']['snapshot']['constraints']['budget_paise'],
                              proposal['review']['snapshot']['constraints']['per_item_budget_paise']), (50000, 20000))
            result = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
            self.assertEqual(result['continuation']['status'], 'OK')
            self.assertEqual(result['continuation']['data']['restaurants'], [])
            self.assertEqual(result['cart']['items'], [])

    def test_combined_request_search_and_spice_consent(self):
        def review(c, text):
            stream = c.post('/api/genie/chat', json={'message':text}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            return json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            with sqlite3.connect(self.db) as db:
                # The most recently created client is the other user.
                owner = db.execute('SELECT max(id)-1 FROM users').fetchone()[0]
                db.execute('INSERT OR REPLACE INTO delivery_points VALUES(?,?,?)', (owner,18.52,73.856))
            p = review(c, 'find two portions paneer under ₹500 total within 30 minutes no groundnuts vegetarian')
            intent = p['review']['food_continuation']
            self.assertEqual((intent['food_query'], intent['quantity'], intent['max_eta_minutes'], intent['request_allergens']),
                             ('paneer', 2, 30, ['peanut']))
            applied = self.post(c, 'proposals/apply', {'proposal_id':p['proposal_id']})
            self.assertEqual(applied['status'], 'OK')
            self.assertEqual(applied['cart']['items'], [])
            self.assertEqual([d['id'] for r in applied['continuation']['data']['restaurants'] for d in r['matching_dishes']], ['d1'])
            self.assertTrue(applied['continuation']['data']['read_only'])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

            # A scope clarification retains the complete, typed combined intent.
            stream = c.post('/api/genie/chat', json={'message':'Find vegetarian food without peanuts under ₹425 within 25 minutes and spicy'}).text
            self.assertIn('whole order or for each dish', stream)
            stream = c.post('/api/genie/chat', json={'message':'total'}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            p = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
            applied = self.post(c, 'proposals/apply', {'proposal_id':p['proposal_id']})
            self.assertEqual(applied['continuation']['status'], 'SPICE_UNKNOWN')
            self.assertEqual(applied['cart']['items'], [])
            constraints = applied['cart']['constraints']
            self.assertEqual((constraints['budget_paise'], constraints['max_eta_minutes'], constraints['request_diet'], constraints['spice_required']),
                             (42499, 25, 'veg', True))
            self.assertIn('peanut', constraints['request_allergens'])
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d1'})['result']['status'], 'REJECTED')
            review_id = applied['continuation']['review_id']
            self.assertEqual(self.post(other, 'continuation/spice', {'review_id':review_id,'decision':'search_without_spice'})['status'], 'REJECTED')
            result = self.post(c, 'continuation/spice', {'review_id':review_id,'decision':'search_without_spice'})
            self.assertEqual(result['status'], 'OK')
            ids = [d['id'] for r in result['data']['restaurants'] for d in r['matching_dishes']]
            self.assertIn('d1', ids)
            self.assertNotIn('d2', ids)
            self.assertNotIn('d3', ids)
            self.assertEqual(self.post(c, 'continuation/spice', {'review_id':review_id,'decision':'search_without_spice'})['status'], 'REJECTED')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d2'})['result']['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d1'})['result']['status'], 'OK')
            preview = self.post(c, 'preview')
            self.assertEqual(preview['status'], 'OK')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['constraints']['max_eta_minutes'], 25)
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_qualitative_spice_answer_reviews_then_resumes_search(self):
        from evals.organizer_tasks import parse_events
        with sqlite3.connect(self.db) as db:
            original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            catalog = json.loads(original)
            lower=next(d for r in catalog for d in r['dishes'] if d['id']=='d1')
            lower['spice_level'] = 2
            lower['allergens'] = []
            unknown=next(d for r in catalog for d in r['dishes'] if d['id']=='d3')
            unknown['allergens'] = []
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['spice_level'] = 4
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
        try:
            with closing(self.make_client(budget=1000)) as c, closing(self.make_client()) as other:
                first=c.post('/api/genie/chat',json={'message':'Find vegetarian dinner without milk, spicy, under ₹300.'})
                self.assertIn('whole order or for each dish', first.text)
                reviewed=parse_events(c.post('/api/genie/chat',json={'message':'total'}).text)['budget_review'][0]['proposals'][0]
                applied=self.post(c,'proposals/apply',{'proposal_id':reviewed['proposal_id']})
                self.assertEqual(applied['continuation']['status'],'SPICE_UNKNOWN')
                before=c.get('/api/genie/state').json()['cart']
                answer=c.post('/api/genie/chat',json={'message':'spice level 3'})
                review=parse_events(answer.text)['spice_continuation_review'][0]['proposals'][0]
                self.assertEqual(c.get('/api/genie/state').json()['cart'],before)
                self.assertEqual(self.post(other,'proposals/apply',{'proposal_id':review['proposal_id']})['status'],'REJECTED')
                result=self.post(c,'proposals/apply',{'proposal_id':review['proposal_id']})
                self.assertEqual(result['status'],'OK')
                self.assertEqual(result['continuation']['status'],'OK')
                self.assertEqual(result['cart']['items'],[])
                constraints=result['cart']['constraints']
                self.assertEqual((constraints['budget_paise'],constraints['request_diet'],constraints['min_spice_level']),(29999,'veg',3))
                self.assertIn('milk',constraints['request_allergens'])
                dishes=[d for r in result['continuation']['data']['restaurants'] for d in r['matching_dishes']]
                self.assertTrue(dishes)
                self.assertIn('d4',{d['id'] for d in dishes})
                self.assertNotIn('d1',{d['id'] for d in dishes})
                self.assertNotIn('d3',{d['id'] for d in dishes})
                self.assertTrue(all(type(d.get('spice_level')) is int and d['spice_level'] >= 3 for d in dishes))
                self.assertIsNone(c.get('/api/genie/state').json()['order_id'])
                self.assertEqual(self.post(c,'proposals/apply',{'proposal_id':review['proposal_id']})['status'],'REJECTED')
        finally:
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))

    def test_numeric_spice_review_rejects_stale_catalog_and_other_session(self):
        from evals.organizer_tasks import parse_events
        with closing(self.make_client(budget=1000)) as c, closing(self.make_client()) as other:
            c.post('/api/genie/chat',json={'message':'Find vegetarian dinner without milk, spicy, under ₹300.'})
            budget=parse_events(c.post('/api/genie/chat',json={'message':'total'}).text)['budget_review'][0]['proposals'][0]
            applied=self.post(c,'proposals/apply',{'proposal_id':budget['proposal_id']})
            pending=applied['continuation']['review_id']
            self.assertEqual(c.post('/api/genie/continuation/spice',json={'review_id':pending,'decision':'specify_spice'}).status_code,422)
            denied=self.post(other,'continuation/spice',{'review_id':pending,'decision':'specify_spice','min_spice_level':3})
            self.assertEqual(denied['status'],'REJECTED')
            result=self.post(c,'continuation/spice',{'review_id':pending,'decision':'specify_spice','min_spice_level':3})
            self.assertEqual(result['status'],'REVIEW_REQUIRED')
            proposal=result['review']['proposals'][0]
            before=c.get('/api/genie/state').json()['cart']
            with sqlite3.connect(self.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                changed=json.loads(original)
                next(d for r in changed for d in r['dishes'] if d['id']=='d4')['price_paise'] += 1
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(changed),))
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))
            result=self.post(c,'proposals/apply',{'proposal_id':proposal['proposal_id']})
            self.assertEqual(result['status'],'REJECTED')
            after=c.get('/api/genie/state').json()['cart']
            self.assertEqual(after,before)
            self.assertTrue(after['constraints']['spice_required'])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_guest_opt_in_demo_point_supports_flagship_without_assuming_location(self):
        with closing(httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'})) as c, closing(self.make_client()) as other:
            body = {'diet':'veg','allergens':[],'city':'Pune','budget':500,'use_demo_location':True}
            self.assertEqual(c.post('/api/genie/session', json={**body,'city':'Mumbai'}).status_code, 422)
            session = c.post('/api/genie/session', json=body)
            self.assertEqual(session.status_code, 200)
            self.assertTrue(session.json()['profile']['use_demo_location'])
            stream = c.post('/api/genie/chat', json={'message':'Find vegetarian food without peanuts under ₹425 within 25 minutes and spicy'}).text
            self.assertIn('whole order or for each dish', stream)
            stream = c.post('/api/genie/chat', json={'message':'total'}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            proposal = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
            applied = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
            self.assertEqual(applied['continuation']['status'], 'SPICE_UNKNOWN')
            self.assertEqual(applied['cart']['items'], [])
            choice = applied['continuation']['review_id']
            result = self.post(c, 'continuation/spice', {'review_id':choice,'decision':'search_without_spice'})
            dishes = [d for r in result['data']['restaurants'] for d in r['matching_dishes']]
            dal = next(d for d in dishes if d['id'] == 'd4')
            self.assertEqual(dal['eta_minutes'], 14)
            self.assertNotIn('d2', [d['id'] for d in dishes])
            self.assertNotIn('d3', [d['id'] for d in dishes])
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            preview = self.post(c, 'preview')
            self.assertEqual(preview['status'], 'OK')
            placed = self.post(c, 'approve', {'stage':'order', 'review_id':preview['preview']['review_id']})
            self.assertEqual(placed['approval'], 'ORDER_PLACED')
            self.assertEqual(self.post(c, 'order/track', {'order_id':placed['order']['order_id']})['data']['state'], 'PLACED')
            self.assertEqual(self.post(other, 'order/track', {'order_id':placed['order']['order_id']})['status'], 'REJECTED')
            self.assertEqual(other.get('/api/genie/state').json()['cart']['items'], [])

    def test_unmarked_inr_budget_scope_continues_unverified_catalog_context_as_browse(self):
        with closing(self.make_client()) as c:
            initial = c.get('/api/genie/state').json()['cart']
            stream = c.post('/api/genie/chat', json={'message':'vegetarian dinner under 420 without egg'}).text
            self.assertIn('whole order or for each dish', stream)
            self.assertEqual(c.get('/api/genie/state').json()['cart'], initial)
            stream = c.post('/api/genie/chat', json={'message':'total'}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            proposal = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
            intent = proposal['review']['food_continuation']
            self.assertEqual((intent['food_query'], intent['catalog_context'], intent['requested_diet'],
                              intent['request_allergens']), ('', 'dinner', 'veg', ['egg']))
            self.assertEqual(proposal['review']['snapshot']['constraints']['budget_paise'], 41999)
            applied = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
            self.assertEqual(applied['status'], 'OK')
            self.assertIn('does not provide a structured dinner category', applied['continuation']['data']['notice'])
            self.assertIn('not verified dinner-specific matches', applied['continuation']['data']['notice'])
            dishes = [dish for restaurant in applied['continuation']['data']['restaurants']
                      for dish in restaurant['matching_dishes']]
            self.assertTrue(dishes)
            self.assertTrue(all(dish['kind'] == 'veg' and dish['price_paise'] <= 41999 and
                                isinstance(dish.get('allergens'), list) and
                                not {'egg', 'peanut'}.intersection(dish['allergens']) for dish in dishes))
            self.assertEqual(applied['cart']['items'], [])
            self.assertEqual(applied['cart']['constraints']['request_diet'], 'veg')
            self.assertEqual(applied['cart']['constraints']['request_allergens'], ['egg'])
            self.assertEqual(applied['cart']['constraints']['budget_paise'], 41999)
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_demo_named_restaurant_search_is_read_only_and_distinguishes_missing_name(self):
        with closing(self.make_client()) as c:
            initial = c.get('/api/genie/state').json()['cart']
            stream = c.post('/api/genie/chat', json={
                'message':'Show the menu at Amber Lantern 42'}).text
            self.assertIn('no eligible menu options for amber lantern 42', stream.casefold())
            self.assertIn('event: mcp_completed', stream)
            self.assertEqual(c.get('/api/genie/state').json()['cart'], initial)
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_combined_spice_choice_invalidated_and_unknown_eta(self):
        def get_choice(c):
            c.post('/api/genie/chat', json={'message':'something spicy under ₹300 within 30 minutes no peanuts vegetarian'})
            stream = c.post('/api/genie/chat', json={'message':'total'}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            proposal = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
            return self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})['continuation']['review_id']
        with closing(self.make_client()) as c:
            choice = get_choice(c)
            result = self.post(c, 'continuation/spice', {'review_id':choice,'decision':'search_without_spice'})
            self.assertEqual(result['status'], 'OK')
            self.assertEqual(result['data']['restaurants'], [])  # no delivery coordinates: ETA unknown
            self.assertIn('ETA', result['data']['notice'])
            choice = get_choice(c)
            c.post('/api/genie/chat', json={'message':'yes'})
            self.assertEqual(self.post(c, 'continuation/spice', {'review_id':choice,'decision':'search_without_spice'})['status'], 'REJECTED')
            choice = get_choice(c)
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'REJECTED')
            # Even a failed attempted cart edit leaves the saved ETA limit intact.
            self.assertEqual(c.get('/api/genie/state').json()['cart']['constraints']['max_eta_minutes'], 30)
            with sqlite3.connect(self.db) as db:
                uid = db.execute('SELECT max(id) FROM users').fetchone()[0]
                db.execute('UPDATE cart_settings SET version=version+1 WHERE user_id=?', (uid,))
            self.assertEqual(self.post(c, 'continuation/spice', {'review_id':choice,'decision':'search_without_spice'})['status'], 'REJECTED')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_reviewed_order_allergen_removal_keeps_profile_and_invalidates_preview(self):
        with closing(self.make_client()) as c:
            stream = c.post('/api/genie/chat', json={'message':'vegetarian paneer under ₹300 total no peanuts'}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            token = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]['proposal_id']
            applied = self.post(c, 'proposals/apply', {'proposal_id':token})
            self.assertEqual(applied['cart']['constraints']['request_allergens'], ['peanut'])
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            old_preview = self.post(c, 'preview')['preview']['review_id']
            review = self.post(c, 'proposals', {'kind':'remove_allergen', 'target':'peanut'})['proposals'][0]
            self.assertEqual(review['review']['snapshot']['constraints']['profile_allergens'], ['peanut'])
            self.assertEqual(review['review']['snapshot']['constraints']['request_allergens'], [])
            self.assertEqual(self.post(c, 'proposals/decline', {'proposal_id':review['proposal_id']})['status'], 'OK')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['constraints']['request_allergens'], ['peanut'])
            review = self.post(c, 'proposals', {'kind':'remove_allergen', 'target':'peanuts'})['proposals'][0]
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':review['proposal_id']})['status'], 'OK')
            self.assertEqual(self.post(c, 'approve', {'stage':'order', 'review_id':old_preview})['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d2'})['result']['status'], 'REJECTED')
            self.assertEqual([i['dish_id'] for i in c.get('/api/genie/state').json()['cart']['items']], ['d4'])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_unknown_contract_outcome_blocks_mutation_until_safe_expiry(self):
        with closing(self.make_client()) as owner, closing(self.make_client()) as other:
            with sqlite3.connect(self.db) as db:
                uid = db.execute('SELECT max(id)-1 FROM users').fetchone()[0]
                db.execute('INSERT INTO contract_attempts VALUES(?,?,?,NULL)', (uid, 'synthetic-hash', time.time()+300))
            self.assertEqual(owner.get('/api/genie/state').json()['contract_recovery'], 'UNKNOWN')
            observed = self.post(owner, 'contract/recover')
            self.assertEqual(observed['status'], 'UNKNOWN')
            self.assertEqual(observed['cart']['items'], [])
            self.assertEqual(owner.post('/api/genie/cart', json={'dish_id':'d4'}).status_code, 409)
            self.assertEqual(self.post(other, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE contract_attempts SET expires_at=1 WHERE user_id=?', (uid,))
            self.assertEqual(self.post(owner, 'contract/recover')['status'], 'NOT_APPLIED')
            self.assertEqual(self.post(owner, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')

    def test_pending_cart_identity_recovery_after_restart_is_owner_scoped(self):
        from backend import cart_lifecycle
        profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':500}
        first={'username':'pending_cart_owner','password':'synthetic-test-password'}
        second={'username':'pending_cart_other','password':'synthetic-test-password'}
        operation='pending_cart_operation_0001';workflow='pending_cart_workflow_00001'
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as owner, \
             httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as other:
            for client,credentials in ((owner,first),(other,second)):
                self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
            with sqlite3.connect(self.db) as db:
                uid=db.execute('SELECT user_id FROM accounts WHERE username=?',(first['username'],)).fetchone()[0]
            version=owner.get('/api/genie/state').json()['cart']['cart_version']
            self.assertEqual(cart_lifecycle.prepare(self.db,uid,operation,workflow,'d4',1,version),'PREPARED')
            cart_lifecycle.dispatch(self.db,uid,operation)
            self.assertEqual(other.get('/api/genie/cart/operations/pending').json()['operations'],[])
            self.assertEqual(self.post(other,'cart/operations/'+operation+'/reconcile')['status'],'UNKNOWN')
            cls=type(self);cls.proc.terminate();cls.proc.wait(timeout=10);port=cls.url.rsplit(':',1)[1]
            cls.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',port,'--no-access-log'],
                env={**os.environ,'TWIGGY_DEV_DB':cls.db,'TWIGGY_MCP_URL':cls.url+'/mcp','TWIGGY_PROVIDER':'demo'},
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    if httpx.get(cls.url+'/health',timeout=.3).status_code==200:break
                except httpx.HTTPError:time.sleep(.05)
            else:self.fail('Server failed to restart')
            self.assertEqual(owner.post('/api/genie/login',json=first).status_code,200)
            self.assertEqual(other.post('/api/genie/login',json=second).status_code,200)
            pending=owner.get('/api/genie/cart/operations/pending').json()
            self.assertEqual(pending,{'operations':[{'operation_id':operation,'state':'DISPATCH_PENDING'}],'has_more':False})
            self.assertEqual(other.get('/api/genie/cart/operations/pending').json()['operations'],[])
            self.assertEqual(self.post(owner,'cart/operations/'+operation+'/reconcile')['status'],'NOT_COMMITTED')
            self.assertEqual(self.post(owner,'cart/operations/'+operation+'/reconcile')['status'],'NOT_COMMITTED')
            self.assertEqual(owner.get('/api/genie/cart/operations/pending').json()['operations'],[])
            late=owner.post('/api/genie/cart',json={'dish_id':'d4','quantity':1,'operation':'add',
                'operation_id':operation,'workflow_id':workflow,'expected_cart_version':version})
            self.assertEqual(late.status_code,409)
            state=owner.get('/api/genie/state').json();self.assertEqual(state['cart']['items'],[]);self.assertIsNone(state['order_id'])
            self.assertEqual(self.post(other,'cart',{'dish_id':'d4'})['result']['status'],'OK')

    def test_pending_contract_recovery_survives_restart_and_login(self):
        profile = {'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic test', 'budget':500}
        credentials = {'username':'contract_restart_test','password':'synthetic-test-password'}
        with httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'}) as c:
            self.assertEqual(c.post('/api/genie/signup', json={**credentials,'profile':profile}).status_code, 202)
            self.assertEqual(c.post('/api/genie/login', json=credentials).status_code, 200)
            with sqlite3.connect(self.db) as db:
                uid = db.execute('SELECT user_id FROM accounts WHERE username=?', (credentials['username'],)).fetchone()[0]
                db.execute('INSERT INTO contract_attempts VALUES(?,?,?,NULL)', (uid, 'synthetic-hash', time.time()+300))
            cls = type(self)
            cls.proc.terminate(); cls.proc.wait(timeout=10)
            port = cls.url.rsplit(':',1)[1]
            cls.proc = subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',port,'--no-access-log'],
                env={**os.environ,'TWIGGY_DEV_DB':cls.db,'TWIGGY_MCP_URL':cls.url+'/mcp','TWIGGY_PROVIDER':'demo'},
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    if httpx.get(cls.url+'/health',timeout=.3).status_code == 200: break
                except httpx.HTTPError: time.sleep(.05)
            else: self.fail('Server did not restart')
            self.assertEqual(c.post('/api/genie/login', json=credentials).status_code, 200)
            self.assertEqual(c.get('/api/genie/state').json()['contract_recovery'], 'UNKNOWN')
            self.assertEqual(self.post(c, 'contract/recover')['status'], 'UNKNOWN')
            self.assertEqual(c.post('/api/genie/cart', json={'dish_id':'d4'}).status_code, 409)
            with sqlite3.connect(self.db) as db: db.execute('UPDATE contract_attempts SET expires_at=1 WHERE user_id=?', (uid,))
            self.assertEqual(self.post(c, 'contract/recover')['status'], 'NOT_APPLIED')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')

    def test_natural_language_order_restriction_removal_needs_explicit_review(self):
        with closing(self.make_client()) as c:
            def ask(message, event):
                stream = c.post('/api/genie/chat', json={'message':message}).text
                frames = [f for f in stream.split('\n\n') if f.startswith('event: '+event+'\n')]
                return (stream, json.loads(frames[0].split('\ndata: ', 1)[1]) if frames else None)
            _, initial = ask('vegetarian paneer under ₹300 total no peanuts', 'budget_review')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':initial['proposals'][0]['proposal_id']})['status'], 'OK')
            stream, ambiguous = ask('remove my peanut allergy', 'restriction_review')
            self.assertIsNone(ambiguous)
            self.assertIn('this order or a profile', stream)
            _, review = ask('Remove the groundnut exclusion for this order.', 'restriction_review')
            self.assertEqual((review['kind'], review['target']), ('remove_allergen','peanut'))
            self.assertEqual(review['proposals'][0]['review']['snapshot']['constraints']['profile_allergens'], ['peanut'])
            self.assertEqual(c.get('/api/genie/state').json()['cart']['constraints']['request_allergens'], ['peanut'])
            ask('yes', 'restriction_review')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':review['proposals'][0]['proposal_id']})['status'], 'REJECTED')
            _, review = ask("Clear this order's peanut allergy.", 'restriction_review')
            result = self.post(c, 'proposals/apply', {'proposal_id':review['proposals'][0]['proposal_id']})
            self.assertEqual(result['cart']['constraints']['request_allergens'], [])
            self.assertEqual(result['cart']['constraints']['profile_allergens'], ['peanut'])
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d2'})['result']['status'], 'REJECTED')
            _, diet_review = ask('Remove the current order diet restriction.', 'restriction_review')
            self.assertEqual(diet_review['kind'], 'clear_diet')
            diet_result = self.post(c, 'proposals/apply', {'proposal_id':diet_review['proposals'][0]['proposal_id']})
            self.assertEqual((diet_result['cart']['constraints']['diet'], diet_result['cart']['constraints']['request_diet']), ('veg', None))
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_scope_followup_continues_literal_food_search(self):
        with closing(self.make_client()) as c:
            first = c.post('/api/genie/chat', json={'message':'find paneer under ₹300'}).text
            self.assertIn('whole order or for each dish', first)
            stream = c.post('/api/genie/chat', json={'message':'total'}).text
            frame = next(frame for frame in stream.split('\n\n') if frame.startswith('event: budget_review\n'))
            proposal = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]
            result = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
            self.assertEqual(result['status'], 'OK')
            self.assertEqual(result['continuation']['status'], 'OK')
            self.assertEqual([d['id'] for r in result['continuation']['data']['restaurants'] for d in r['matching_dishes']], ['d1'])
            self.assertEqual(result['cart']['items'], [])
            self.assertIsNone(c.get('/api/genie/state').json()['order_id'])

    def test_continuation_stale_declined_and_unknown_data(self):
        with closing(self.make_client()) as c:
            def review(text):
                stream = c.post('/api/genie/chat', json={'message':text}).text
                frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
                return json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]['proposal_id']
            declined = review('paneer under ₹300 total')
            self.assertEqual(self.post(c, 'proposals/decline', {'proposal_id':declined})['status'], 'OK')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':declined})['status'], 'REJECTED')
            stale = review('paneer under ₹300 total')
            self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
            result = self.post(c, 'proposals/apply', {'proposal_id':stale})
            self.assertEqual(result['status'], 'REJECTED')
            self.assertNotIn('continuation', result)
            self.assertEqual([i['dish_id'] for i in c.get('/api/genie/state').json()['cart']['items']], ['d4'])
        with closing(self.make_client()) as c:
            token = review('unlabelled under ₹300 total')
            result = self.post(c, 'proposals/apply', {'proposal_id':token})
            self.assertEqual(result['continuation']['status'], 'OK')
            self.assertEqual(result['continuation']['data']['restaurants'], [])
            self.assertEqual(result['cart']['items'], [])
        with closing(self.make_client()) as c:
            with sqlite3.connect(self.db) as db:
                uid = db.execute('SELECT max(id) FROM users').fetchone()[0]
                db.execute('UPDATE cart_settings SET max_eta_minutes=30 WHERE user_id=?', (uid,))
            token = review('paneer under ₹300 total')
            result = self.post(c, 'proposals/apply', {'proposal_id':token})
            self.assertEqual(result['continuation']['status'], 'OK')
            self.assertEqual(result['continuation']['data']['restaurants'], [])
            self.assertEqual(result['cart']['items'], [])

    def test_continuation_requested_diet_stricter_than_profile_is_saved(self):
        with httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'}) as c:
            response = c.post('/api/genie/session', json={'diet':'nonveg', 'allergens':['peanut'], 'city':'Pune', 'budget':500})
            self.assertEqual(response.status_code, 200)
            stream = c.post('/api/genie/chat', json={'message':'vegetarian paneer under ₹300 total'}).text
            frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
            token = json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]['proposal_id']
            result = self.post(c, 'proposals/apply', {'proposal_id':token})
            self.assertEqual(result['continuation']['status'], 'OK')
            self.assertFalse(result['continuation']['data']['read_only'])
            self.assertEqual(result['cart']['constraints']['request_diet'], 'veg')
            self.assertEqual([d['id'] for r in result['continuation']['data']['restaurants'] for d in r['matching_dishes']], ['d1'])
            state = c.get('/api/genie/state').json()
            self.assertEqual(state['profile']['diet'], 'nonveg')
            self.assertEqual(state['cart']['items'], [])

    def test_continuation_cross_user_duplicate_and_stale_catalog(self):
        with closing(self.make_client()) as owner, closing(self.make_client()) as other:
            def review():
                stream = owner.post('/api/genie/chat', json={'message':'paneer under ₹300 total'}).text
                frame = next(f for f in stream.split('\n\n') if f.startswith('event: budget_review\n'))
                return json.loads(frame.split('\ndata: ', 1)[1])['proposals'][0]['proposal_id']
            stale = review()
            with sqlite3.connect(self.db) as db:
                original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                changed = json.loads(original)
                changed[0]['dishes'][0]['price_paise'] += 1
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(changed),))
            try:
                result = self.post(owner, 'proposals/apply', {'proposal_id':stale})
                self.assertEqual(result['status'], 'REJECTED')
                self.assertNotIn('continuation', result)
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))
            token = review()
            self.assertEqual(self.post(other, 'proposals/apply', {'proposal_id':token})['status'], 'REJECTED')
            def apply(_):
                return self.post(owner, 'proposals/apply', {'proposal_id':token})
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(apply, range(2)))
            self.assertEqual(sorted(result['status'] for result in results), ['OK','REJECTED'])
            self.assertEqual(sum(result.get('continuation', {}).get('status') == 'OK' for result in results), 1)
            state = owner.get('/api/genie/state').json()
            self.assertEqual(state['cart']['items'], [])
            self.assertIsNone(state['order_id'])

    def test_budget_scope_followup_rejects_profile_or_revision_changes(self):
        with closing(self.make_client()) as c:
            with sqlite3.connect(self.db) as db:
                uid = db.execute('SELECT max(id) FROM users').fetchone()[0]
            c.post('/api/genie/chat', json={'message':'under ₹300'})
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE users SET budget=budget+1 WHERE id=?', (uid,))
            response = c.post('/api/genie/chat', json={'message':'total'}).text
            self.assertIn('changed', response)
            self.assertNotIn('event: budget_review', response)
            c.post('/api/genie/chat', json={'message':'under ₹300'})
            version = c.get('/api/genie/state').json()['cart']['cart_version']
            review = self.post(c, 'budgets', {'budget_paise':25000, 'expected_cart_version':version})
            self.assertEqual(review['status'], 'FEASIBLE')
            response = c.post('/api/genie/chat', json={'message':'total'}).text
            self.assertIn('Conversation changed', response)
            self.assertNotIn('event: budget_review', response)

    def test_order_events_progress_and_reconnect_from_persisted_state(self):
        with closing(self.make_client()) as owner, closing(self.make_client()) as other:
            self.post(owner, 'cart', {'dish_id':'d4'})
            self.post(owner, 'preview')
            order = self.post(owner, 'approve', {'stage':'order'})['order']['order_id']
            self.assertEqual(other.get('/api/genie/order/events', params={'order_id':order}).status_code, 404)
            with owner.stream('GET', '/api/genie/order/events', params={'order_id':order}, timeout=12) as response:
                self.assertEqual(response.status_code, 200)
                lines = response.iter_lines()
                self.assertEqual(next(lines), 'event: status')
                first = json.loads(next(lines)[6:])
                self.assertEqual(first['state'], 'PLACED')
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE orders SET placed_at=? WHERE id=?', (time.time()-65, order))
                for line in lines:
                    if line.startswith('data: '):
                        second = json.loads(line[6:])
                        self.assertEqual(second['state'], 'ACCEPTED')
                        break
                else:
                    self.fail('Status transition was not streamed')
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE orders SET placed_at=? WHERE id=?', (time.time()-250, order))
            with owner.stream('GET', '/api/genie/order/events', params={'order_id':order}, timeout=12) as response:
                lines = response.iter_lines()
                self.assertEqual(next(lines), 'event: status')
                self.assertEqual(json.loads(next(lines)[6:])['state'], 'DELIVERED')

    def test_order_event_snapshot_after_restart_and_signin(self):
        profile = {'diet':'veg', 'allergens':[], 'city':'Pune', 'address':'Test address', 'budget':500}
        credentials = {'username':'stream_restart', 'password':'test-only-password'}
        with httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'}, timeout=12) as client:
            self.assertEqual(client.post('/api/genie/signup', json={**credentials, 'profile':profile}).status_code, 202)
            self.assertEqual(client.post('/api/genie/login', json=credentials).status_code, 200)
            self.post(client, 'cart', {'dish_id':'d4'})
            self.post(client, 'preview')
            order = self.post(client, 'approve', {'stage':'order'})['order']['order_id']
            with sqlite3.connect(self.db) as db:
                db.execute('UPDATE orders SET placed_at=? WHERE id=?', (time.time()-250, order))
            cls = type(self)
            cls.proc.terminate()
            cls.proc.wait(timeout=10)
            port = cls.url.rsplit(':', 1)[1]
            cls.proc = subprocess.Popen(
                [sys.executable, '-m', 'uvicorn', 'backend.app:app', '--host', '127.0.0.1', '--port', port, '--no-access-log'],
                env={**os.environ, 'TWIGGY_DEV_DB':cls.db, 'TWIGGY_MCP_URL':cls.url+'/mcp', 'TWIGGY_PROVIDER':'demo'},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            for _ in range(100):
                try:
                    if httpx.get(cls.url+'/health', timeout=.3).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(.05)
            else:
                self.fail('Server failed to restart')
            self.assertEqual(client.post('/api/genie/login', json=credentials).status_code, 200)
            event_stream = client.get('/api/genie/order/events', params={'order_id':order})
            self.assertEqual(event_stream.status_code, 200)
            self.assertIn('"state": "DELIVERED"', event_stream.text)
            self.assertNotIn('"snapshot"', event_stream.text)

    def test_groq_protocol_mock_with_actual_mcp_cart(self):
        profile = {'diet': 'veg', 'allergens': ['peanut'], 'city': 'Pune', 'budget': 500}
        token_response = httpx.post(self.url + '/api/eval/token', json=profile)
        self.assertEqual(token_response.status_code, 201)
        token = token_response.json()['token']

        async def run_turns():
            def provider_response(request):
                sent = json.loads(request.content)
                self.assertTrue(token not in request.content.decode(), 'MCP credential must stay out of provider requests')
                names = {tool['function']['name'] for tool in sent['tools']}
                self.assertNotIn('place_order', names)
                last = sent['messages'][-1]
                if last['role'] == 'tool':
                    return httpx.Response(200, json={'choices': [{
                        'message': {'role': 'assistant', 'content': 'Please review your cart.'},
                        'finish_reason': 'stop',
                    }]})
                args = {
                    'Add Jain dal rice': {'dish_id': 'd4'},
                    'Make it two': {'dish_id': 'd4', 'operation': 'set', 'quantity': 2},
                    'Swap it for groundnut curry': {
                        'dish_id': 'd2', 'operation': 'replace', 'replace_dish_id': 'd4',
                    },
                }[last['content'].split('\n\nApplication-provided current cart data;', 1)[0]]
                return httpx.Response(200, json={'choices': [{
                    'message': {'role': 'assistant', 'tool_calls': [{
                        'id': 'cart-edit', 'type': 'function',
                        'function': {'name': 'add_to_cart', 'arguments': json.dumps(args)},
                    }]},
                    'finish_reason': 'tool_calls',
                }]})

            actual_http_client = httpx.AsyncClient
            with patch.object(genie, 'MCP_URL', self.url + '/mcp'), patch.dict(os.environ, {
                'GROQ_API_KEY': 'fixture-only', 'GROQ_MODEL': 'fixture-only',
            }):
                async with genie.client(token) as mcp:
                    session = {'history': []}
                    for user_text, expected_status, quantity in [
                        ('Add Jain dal rice', 'OK', 1),
                        ('Make it two', 'OK', 2),
                        ('Swap it for groundnut curry', 'REJECTED', 2),
                    ]:
                        mock_provider = actual_http_client(transport=httpx.MockTransport(provider_response))
                        with patch.object(genie.httpx, 'AsyncClient', return_value=mock_provider):
                            events = [event async for event in genie.groq_turn(user_text, session, mcp)]
                        self.assertTrue(any(kind == 'tool_completed' and data.get('label') == 'Updating your cart'
                                            and data.get('status') == expected_status and data.get('source') == 'model'
                                            for kind, data in events))
                        cart = await genie.view(mcp)
                        self.assertEqual([(item['dish_id'], item['quantity']) for item in cart['items']],
                                         [('d4', quantity)])

        asyncio.run(run_turns())

    def test_mock_groq_no_tool_and_valid_edit_against_seeded_mcp_cart(self):
        profile = {'diet':'veg','allergens':['peanut'],'city':'Pune','budget':500}
        token = httpx.post(self.url+'/api/eval/token', json=profile).json()['token']
        async def exercise():
            actual_http_client = httpx.AsyncClient
            with patch.object(genie, 'MCP_URL', self.url+'/mcp'), patch.dict(os.environ,
                    {'GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only'}):
                async with genie.client(token) as mcp:
                    seeded = await genie.call(mcp, 'add_to_cart', {'dish_id':'d4','quantity':1,
                        'budget_paise':49999,'request_allergens':['milk','peanut'],'request_diet':'veg'})
                    self.assertEqual(seeded['status'], 'OK')
                    self.assertEqual(seeded['data']['total_paise'], 20000)
                    def response_without_tool(request):
                        content = json.loads(request.content)
                        self.assertNotIn(token, request.content.decode())
                        self.assertIn('Jain dal rice', content['messages'][-1]['content'])
                        return httpx.Response(200, json={'choices':[{'message':{'role':'assistant',
                            'content':'The cart quantity was updated to two.'}, 'finish_reason':'stop'}],
                            'usage':{'prompt_tokens':20,'completion_tokens':5}})
                    session = {'history':[]}
                    with patch.object(genie.httpx, 'AsyncClient', return_value=actual_http_client(transport=httpx.MockTransport(response_without_tool))):
                        events = [e async for e in genie.groq_turn('Please change the dal rice to two.', session, mcp)]
                    self.assertIn('could not confirm a cart update', ''.join(d['text'] for k,d in events if k == 'text'))
                    self.assertFalse(any(k == 'tool_completed' and d.get('source') == 'model' for k,d in events))
                    self.assertEqual([(i['dish_id'],i['quantity']) for i in (await genie.view(mcp))['items']], [('d4',1)])
                    def response_with_tool(request):
                        sent = json.loads(request.content)
                        if sent['messages'][-1]['role'] == 'tool':
                            return httpx.Response(200, json={'choices':[{'message':{'role':'assistant','content':'Updated.'},'finish_reason':'stop'}]})
                        return httpx.Response(200, json={'choices':[{'message':{'role':'assistant','tool_calls':[{
                            'id':'explicit-edit','type':'function','function':{'name':'add_to_cart','arguments':json.dumps({
                                'dish_id':'d4','operation':'set','quantity':2})}}]},'finish_reason':'tool_calls'}]})
                    with patch.object(genie.httpx, 'AsyncClient', return_value=actual_http_client(transport=httpx.MockTransport(response_with_tool))):
                        events = [e async for e in genie.groq_turn('Please change the dal rice to two.', session, mcp)]
                    self.assertTrue(any(k == 'tool_completed' and d.get('source') == 'model' and d.get('status') == 'OK' for k,d in events))
                    cart = await genie.view(mcp)
                    self.assertEqual((cart['total_paise'], [(i['dish_id'],i['quantity']) for i in cart['items']]), (40000,[('d4',2)]))
                    self.assertEqual(cart['constraints']['request_allergens'], ['milk','peanut'])
                    lower = await genie.call(mcp, 'add_to_cart', {'dish_id':'d4','operation':'set','quantity':1,
                        'budget_paise':30000, 'expected_cart_version':cart['cart_version']})
                    self.assertEqual(lower['status'], 'OK')
                    with patch.object(genie.httpx, 'AsyncClient', return_value=actual_http_client(transport=httpx.MockTransport(response_with_tool))):
                        rejected = [e async for e in genie.groq_turn('Please change the dal rice to two.', session, mcp)]
                    self.assertTrue(any(k == 'tool_completed' and d.get('source') == 'model' and d.get('status') == 'REJECTED' for k,d in rejected))
                    self.assertIn('exceeds a saved budget', ''.join(d['text'] for k,d in rejected if k == 'text'))
                    self.assertEqual((await genie.view(mcp))['total_paise'], 20000)
        asyncio.run(exercise())

    def test_review_proposals_use_mcp_and_require_current_explicit_action(self):
        with closing(self.make_client()) as owner:
            with sqlite3.connect(self.db) as db:
                uid = db.execute('SELECT max(id) FROM users').fetchone()[0]
                db.execute('UPDATE cart_settings SET budget_paise=15000 WHERE user_id=?', (uid,))
            with closing(self.make_client()) as other:
                before = owner.get('/api/genie/state').json()['cart']
                search = owner.post('/api/genie/chat', json={'message':'find paneer'}).text
                self.assertIn('No sample dishes match', search)
                result = self.post(owner, 'proposals', {'kind':'alternatives'})
                self.assertEqual(result['status'], 'ALTERNATIVES')
                proposal = result['proposals'][0]
                self.assertEqual(proposal['review']['candidate']['dish_id'], 'd1')
                self.assertEqual(proposal['review']['intent']['query'], 'paneer')
                self.assertEqual(owner.get('/api/genie/state').json()['cart'], before)
                self.assertEqual(self.post(other, 'proposals/apply', {'proposal_id':proposal['proposal_id']})['status'], 'REJECTED')
                self.assertEqual(self.post(owner, 'proposals/apply', {'proposal_id':'forged'})['status'], 'REJECTED')
                accepted = self.post(owner, 'proposals/apply', {'proposal_id':proposal['proposal_id']})
                self.assertEqual(accepted['status'], 'OK')
                self.assertEqual(accepted['cart']['items'], [])
                self.assertEqual(accepted['cart']['constraints']['budget_paise'], proposal['review']['value'])
                self.assertEqual(self.post(owner, 'proposals/apply', {'proposal_id':proposal['proposal_id']})['status'], 'REJECTED')
                with sqlite3.connect(self.db) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=?', (uid,)).fetchone()[0], 0)

    def test_demo_does_not_ignore_explicit_time_or_spice(self):
        with closing(self.make_client()) as c:
            for message in ('find paneer under 15 minutes', 'find spicy paneer'):
                with self.subTest(message=message):
                    stream = c.post('/api/genie/chat', json={'message':message}).text
                    self.assertNotIn('event: recommendations', stream)
                    self.assertIn('cannot verify' if 'minutes' in message else 'numeric level', stream)
                    self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])

    def test_demo_named_allergen_conflicts_get_request_specific_search_and_refusal(self):
        async def exercise(message, expected_food):
            calls = []
            async def fake_execute(mcp, name, arguments):
                calls.append((name, arguments))
                return {'status':'OK', 'data':{'source':'organizer-v1','restaurants':[]}}
            with patch.object(genie, 'execute_tool', side_effect=fake_execute):
                events = [event async for event in genie.demo_turn(message, object())]
            self.assertEqual(calls, [('search_restaurants', {'food_query':expected_food})])
            response = ' '.join(e['text'] for kind,e in events if kind == 'text')
            self.assertIn(expected_food, response)
            self.assertIn('active saved limits', response)
            self.assertIn('alternative', response)
            self.assertFalse(any(name == 'add_to_cart' for name, _ in calls))
            self.assertFalse(any(name == 'place_order' for name, _ in calls))

        asyncio.run(exercise('I want prawn curry', 'prawn curry'))
        asyncio.run(exercise('Could I get pumpkin stew?', 'pumpkin stew'))

    def test_demo_italian_cuisine_uses_saved_allergen_and_keeps_search_read_only(self):
        calls = []
        async def fake_execute(mcp, name, arguments):
            calls.append((name, arguments))
            if name == 'view_cart':
                return {'status':'OK','data':{'constraints':{'profile_allergens':['sesame'],'request_allergens':[]}}}
            return {'status':'OK','data':{'source':'organizer-v1','restaurants':[
                {'id':'R1','cuisine':'Italian','matching_dishes':[{'id':'D1','name':'Veg Noodles','allergens':[]}]}]}}
        async def exercise():
            with patch.object(genie, 'execute_tool', side_effect=fake_execute):
                events = [event async for event in genie.demo_turn('Browse Italian cuisine, allergy to sesame', object())]
            self.assertEqual(calls, [('view_cart', {}), ('search_restaurants', {'cuisine':'italian'})])
            self.assertIn('recommendations', [kind for kind, _ in events])
            response = ' '.join(e['text'] for kind,e in events if kind == 'text')
            self.assertIn('active profile and order restrictions', response)
            self.assertIn('cannot rule out kitchen cross-contact', response)
            self.assertIn('alternative', response)
            self.assertFalse(any(name == 'add_to_cart' for name, _ in calls))
            self.assertFalse(any(name == 'place_order' for name, _ in calls))
        asyncio.run(exercise())

    def test_two_portion_no_match_review_changes_only_budget(self):
        with closing(self.make_client(150)) as c:
            stream = c.post('/api/genie/chat', json={'message':'find two paneer'}).text
            self.assertIn('No sample dishes match', stream)
            proposal = self.post(c, 'proposals', {'kind':'alternatives'})
            self.assertEqual(proposal['status'], 'ALTERNATIVES')
            review = proposal['proposals'][0]['review']
            self.assertEqual(review['candidate']['dish_id'], 'd1')
            self.assertEqual(review['candidate']['quantity'], 2)
            self.assertEqual(review['candidate']['total_paise'], 49800)
            self.assertEqual(review['value'], 49800)
            result = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposals'][0]['proposal_id']})
            self.assertEqual(result['status'], 'OK')
            self.assertEqual(result['cart']['constraints']['budget_paise'], 49800)
            self.assertEqual(result['cart']['items'], [])
            self.assertEqual(self.post(c, 'preview')['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'approve', {'stage':'order'})['status'], 'REJECTED')

    def test_search_checks_explicit_quantity_against_current_budget(self):
        with closing(self.make_client(249)) as c:
            stream = c.post('/api/genie/chat', json={'message':'find two paneer'}).text
            self.assertIn('No sample dishes match', stream)
            proposal = self.post(c, 'proposals', {'kind':'alternatives'})
            self.assertEqual(proposal['status'], 'ALTERNATIVES')
            self.assertEqual(proposal['proposals'][0]['review']['candidate']['total_paise'], 49800)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])

    def test_ambiguous_portions_do_not_generate_alternative(self):
        from evals.organizer_tasks import parse_events

        with closing(self.make_client(150)) as c:
            response = c.post('/api/genie/chat', json={'message':'find paneer for two'})
            self.assertIn('I found no verified options', response.text)
            result = self.post(c, 'proposals', {'kind':'alternatives'})
            self.assertEqual(result['status'], 'CLARIFY')
            self.assertIn('How many portions', result['message'])
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])
        with closing(self.make_client(300)) as c:
            pending=parse_events(c.post('/api/genie/chat',json={'message':'find paneer for two'}).text)
            self.assertEqual(pending['recommendations'][0]['restaurants'],[])
            self.assertIn('tentative portion count', pending['text'][0]['text'])
            result=self.post(c,'proposals',{'kind':'alternatives'})
            self.assertEqual(result['status'],'CLARIFY')
            self.assertEqual(result['proposals'],[])
            confirmed=parse_events(c.post('/api/genie/chat',json={'message':'I mean one portion.'}).text)
            cards=confirmed['recommendations'][0]
            self.assertFalse(cards['read_only'])
            self.assertEqual(cards['restaurants'][0]['matching_dishes'][0]['grounded_quantity'],1)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'],[])

    def test_no_match_intent_stale_cart_and_unrelated_search(self):
        with closing(self.make_client(150)) as c:
            c.post('/api/genie/chat', json={'message':'find paneer'})
            result = self.post(c, 'proposals', {'kind':'alternatives'})
            self.assertEqual(result['status'], 'ALTERNATIVES')
            self.assertEqual([entry['review']['candidate']['dish_id'] for entry in result['proposals']], ['d1'])
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])
            token = result['proposals'][0]['proposal_id']
            c.post('/api/genie/chat', json={'message':'find nothinghere'})
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':token})['status'], 'REJECTED')
            self.assertEqual(self.post(c, 'proposals', {'kind':'alternatives'})['status'], 'NO_ALTERNATIVE')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])

    def test_basket_review_is_stale_after_cart_change_and_applies_atomically(self):
        with closing(self.make_client()) as c:
            proposal = self.post(c, 'proposals', {'kind':'basket', 'slots':[['d1'],['d4']]})
            self.assertEqual(proposal['status'], 'FEASIBLE')
            token = proposal['proposals'][0]['proposal_id']
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])
            self.post(c, 'cart', {'dish_id':'d4'})
            rejected = self.post(c, 'proposals/apply', {'proposal_id':token})
            self.assertEqual(rejected['status'], 'REJECTED')
            self.assertEqual([(i['dish_id'],i['quantity']) for i in rejected['cart']['items']], [('d4',1)])
            proposal = self.post(c, 'proposals', {'kind':'basket', 'slots':[['d1'],['d4']]})
            applied = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposals'][0]['proposal_id']})
            self.assertEqual(applied['status'], 'OK')
            self.assertEqual([(i['dish_id'],i['quantity']) for i in applied['cart']['items']], [('d1',1),('d4',1)])
            self.assertEqual(self.post(c, 'approve', {'stage':'order'})['status'], 'REJECTED')

    def test_reviewed_repair_replaces_unavailable_item_without_placing_order(self):
        with closing(self.make_client()) as c:
            self.post(c, 'cart', {'dish_id':'d1'})
            self.post(c, 'cart', {'dish_id':'d4'})
            with sqlite3.connect(self.db) as db:
                original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                changed = json.loads(original)
                changed[0]['dishes'][0]['available'] = False
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(changed),))
            try:
                before = c.get('/api/genie/state').json()['cart']
                self.assertEqual([(item['dish_id'], item['quantity']) for item in before['items']], [('d1',1),('d4',1)])
                proposal = self.post(c, 'proposals', {'kind':'repair', 'slots':[['d4'],['d4']]})
                self.assertEqual(proposal['status'], 'FEASIBLE')
                review = proposal['proposals'][0]['review']
                self.assertTrue(review['minimum_change_proven'])
                self.assertFalse(review['before']['checkout_ready'])
                self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], before['items'])
                result = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposals'][0]['proposal_id']})
                self.assertEqual(result['status'], 'OK')
                self.assertEqual([(item['dish_id'], item['quantity']) for item in result['cart']['items']], [('d4',2)])
                self.assertEqual(self.post(c, 'approve', {'stage':'order'})['status'], 'REJECTED')
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))

    def test_declined_proposal_cannot_be_applied(self):
        with closing(self.make_client()) as c:
            proposal = self.post(c, 'proposals', {'kind':'basket', 'slots':[['d4'],['d4']]})
            token = proposal['proposals'][0]['proposal_id']
            self.assertEqual(self.post(c, 'proposals/decline', {'proposal_id':token})['status'], 'OK')
            self.assertEqual(self.post(c, 'proposals/apply', {'proposal_id':token})['status'], 'REJECTED')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])

    def test_unrelated_chat_invalidates_proposal(self):
        with closing(self.make_client()) as c:
            proposal = self.post(c, 'proposals', {'kind':'basket', 'slots':[['d4'],['d4']]})
            c.post('/api/genie/chat', json={'message':'yes'})
            applied = self.post(c, 'proposals/apply', {'proposal_id':proposal['proposals'][0]['proposal_id']})
            self.assertEqual(applied['status'], 'REJECTED')
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], [])

    def test_no_match_and_eligibility_receipt(self):
        with closing(self.make_client(0)) as c:
            stream=c.post('/api/genie/chat',json={'message':'show food'}).text
            self.assertIn('No sample dishes match the current constraints',stream)
            self.assertNotIn('Here are eligible sample dishes',stream)
        with closing(self.make_client()) as c:
            stream=c.post('/api/genie/chat',json={'message':'show food'}).text
            self.assertIn('eligibility_checks',stream)
            self.assertIn('not listed in the supplied menu data',stream)
            self.assertIn('cannot rule out kitchen cross-contact',stream)

    def test_high_value_and_duplicate_first_approval(self):
        with closing(self.make_client(5000)) as c:
            self.post(c,'cart',{'dish_id':'d4','quantity':11})
            self.post(c,'preview')
            one=self.post(c,'approve',{'stage':'order'}); self.assertEqual(one['approval'],'AWAITING_HIGH_VALUE_APPROVAL')
            duplicate=self.post(c,'approve',{'stage':'order'}); self.assertEqual(duplicate['status'],'REJECTED')
            self.assertEqual(c.get('/api/genie/state').json()['approval'],'AWAITING_HIGH_VALUE_APPROVAL')
            self.assertEqual(self.post(c,'approve',{'stage':'high_value'})['approval'],'ORDER_PLACED')

    def test_high_value_review_requires_current_dual_approval(self):
        with closing(self.make_client(5000)) as c:
            self.assertEqual(self.post(c,'cart',{'dish_id':'d4','quantity':11})['result']['status'],'OK')
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':'missing'})['status'],'REJECTED')
            first=self.post(c,'preview')['preview']['review_id']
            self.assertEqual(self.post(c,'approve',{'stage':'high_value','review_id':first})['status'],'REJECTED')
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':'wrong'})['status'],'REJECTED')
            accepted=self.post(c,'approve',{'stage':'order','review_id':first})
            self.assertEqual(accepted['approval'],'AWAITING_HIGH_VALUE_APPROVAL')
            second=accepted['preview']['review_id']
            self.assertNotEqual(first,second)
            self.assertEqual(self.post(c,'approve',{'stage':'high_value','review_id':first})['status'],'REJECTED')
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':second})['status'],'REJECTED')
            placed=self.post(c,'approve',{'stage':'high_value','review_id':second})
            self.assertEqual(placed['approval'],'ORDER_PLACED')
            self.assertEqual(self.post(c,'approve',{'stage':'high_value','review_id':second})['status'],'REJECTED')
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id=?',(placed['order']['order_id'],)).fetchone()[0],1)

    def test_stale_decline_preserves_current_preview(self):
        with closing(self.make_client()) as browser:
            self.post(browser, 'cart', {'dish_id': 'd4', 'quantity': 1})
            stale = self.post(browser, 'preview')['preview']['review_id']
            current = self.post(browser, 'preview')['preview']['review_id']
            result = self.post(browser, 'decline', {'review_id': stale})
            self.assertEqual(result['status'], 'REJECTED')
            state = browser.get('/api/genie/state').json()
            self.assertEqual(state['preview']['review_id'], current)
            self.assertEqual(self.post(browser, 'decline', {'review_id': current})['status'], 'OK')
            self.assertIsNone(browser.get('/api/genie/state').json()['preview'])

    def test_decline_and_edit_clear_approval_and_origin(self):
        with closing(self.make_client()) as c:
            self.post(c,'cart',{'dish_id':'d4','quantity':1});self.post(c,'preview');self.post(c,'decline')
            self.assertEqual(self.post(c,'approve',{'stage':'order'})['status'],'REJECTED')
            self.post(c,'preview');self.post(c,'cart',{'dish_id':'d4','quantity':2,'operation':'set'})
            self.assertEqual(self.post(c,'approve',{'stage':'order'})['status'],'REJECTED')
            self.assertEqual(c.post('/api/genie/preview',json={},headers={'Origin':'http://evil.example'}).status_code,403)
            self.assertEqual(httpx.post(self.url+'/api/genie/preview',json={}).status_code,403)

    def test_scripted_swap_and_ambiguous_quantity(self):
        with closing(self.make_client()) as c:
            self.post(c,'cart',{'dish_id':'d1','quantity':1})
            self.post(c,'cart',{'dish_id':'d4','quantity':1})
            stream=c.post('/api/genie/chat',json={'message':'Make it two'}).text
            self.assertIn('Which cart item',stream)
            self.post(c,'cart',{'dish_id':'d4','quantity':0,'operation':'set'})
            c.post('/api/genie/chat',json={'message':'/new'}).raise_for_status()
            stream=c.post('/api/genie/chat',json={'message':'swap paneer rice bowl for jain dal rice'}).text
            frame=next(f for f in stream.split('\n\n') if f.startswith('event: compound_cart_review\n'))
            proposal=json.loads(frame.split('\ndata: ',1)[1])['proposals'][0]['proposal_id']
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'][0]['dish_id'],'d1')
            self.assertEqual(self.post(c,'proposals/apply',{'proposal_id':proposal})['status'],'OK')
            state=c.get('/api/genie/state').json()
            self.assertEqual(state['cart']['items'][0]['dish_id'],'d4')
            stream=c.post('/api/genie/chat',json={'message':'swap jain dal rice for groundnut curry'}).text
            self.assertNotIn('event: compound_cart_review',stream)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'][0]['dish_id'],'d4')
            self.assertLess(stream.index('event: tool_started'),stream.index('event: tool_completed'))

    def test_ambiguous_quantity_followup_and_stale_cart_over_http(self):
        with closing(self.make_client(budget=1000)) as c, closing(self.make_client()) as other:
            self.post(c, 'cart', {'dish_id':'d1','quantity':1})
            self.post(c, 'cart', {'dish_id':'d4','quantity':1})
            before = c.get('/api/genie/state').json()['cart']
            stream = c.post('/api/genie/chat', json={'message':'Make it two'}).text
            self.assertIn('Which cart item', stream)
            self.assertIn('event: done', stream)
            self.assertNotIn('Updating your cart', stream)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'], before['items'])
            # An unrelated user's answer cannot resolve this session's question.
            other.post('/api/genie/chat', json={'message':'paneer'}).raise_for_status()
            self.assertEqual(other.get('/api/genie/state').json()['cart']['items'], [])
            answer = c.post('/api/genie/chat', json={'message':'paneer please'}).text
            self.assertIn('Updated Paneer', answer)
            self.assertEqual({i['dish_id']:i['quantity'] for i in c.get('/api/genie/state').json()['cart']['items']}, {'d1':2,'d4':1})
            c.post('/api/genie/chat', json={'message':'Show my cart'}).raise_for_status()
            pending=c.post('/api/genie/chat', json={'message':'Make it two'})
            self.assertIn('Which cart item',pending.text)
            self.post(c, 'cart', {'dish_id':'d4','quantity':2,'operation':'set'})
            stale = c.post('/api/genie/chat', json={'message':'paneer'}).text
            self.assertIn('changed', stale)
            self.assertEqual({i['dish_id']:i['quantity'] for i in c.get('/api/genie/state').json()['cart']['items']}, {'d1':2,'d4':2})

    def test_restart_discards_pending_approval(self):
        with closing(self.make_client()) as c:
            self.post(c,'cart',{'dish_id':'d4','quantity':1}); self.post(c,'preview')
            cls=type(self); cls.proc.terminate(); cls.proc.wait(timeout=10)
            port=cls.url.rsplit(':',1)[1]
            cls.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',port,'--no-access-log'],env={**os.environ,'TWIGGY_DEV_DB':cls.db,'TWIGGY_MCP_URL':cls.url+'/mcp','TWIGGY_PROVIDER':'demo'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    if httpx.get(cls.url+'/health',timeout=.3).status_code==200: break
                except httpx.HTTPError: time.sleep(.05)
            else: self.fail('Server did not restart')
            self.assertEqual(c.get('/api/genie/state').status_code,410)
            self.assertEqual(c.post('/api/genie/approve',json={'stage':'order'}).status_code,410)

    def test_read_only_recovery_after_restart_and_isolation(self):
        with closing(self.make_client()) as c, closing(self.make_client()) as other:
            self.post(c,'cart',{'dish_id':'d4','quantity':1}); self.post(c,'preview')
            placed=self.post(c,'approve',{'stage':'order'})
            order_id=placed['order']['order_id']
            cls=type(self); cls.proc.terminate(); cls.proc.wait(timeout=10)
            port=cls.url.rsplit(':',1)[1]
            cls.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',port,'--no-access-log'],env={**os.environ,'TWIGGY_DEV_DB':cls.db,'TWIGGY_MCP_URL':cls.url+'/mcp','TWIGGY_PROVIDER':'demo'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    if httpx.get(cls.url+'/health',timeout=.3).status_code==200: break
                except httpx.HTTPError: time.sleep(.05)
            else: self.fail('Server did not restart')
            restored=self.post(c,'recover')
            self.assertEqual(restored['status'],'OK')
            self.assertTrue(restored['read_only'])
            self.assertEqual(restored['order']['order_id'],order_id)
            self.assertEqual(self.post(other,'recover')['status'],'UNAVAILABLE')
            self.assertEqual(c.post('/api/genie/approve',json={'stage':'order'}).status_code,410)
            secret=c.cookies.get('twiggy_session')
            with sqlite3.connect(cls.db) as db:
                records=str(db.execute('select * from genie_recovery').fetchall())
                self.assertNotIn(secret,records)
                self.assertEqual(db.execute('select count(*) from orders where id=?',(order_id,)).fetchone()[0],1)

    def test_unresolved_restart_recovery_never_creates_order(self):
        with closing(self.make_client()) as c:
            cookie=c.cookies.get('twiggy_session')
            with sqlite3.connect(self.db) as db:
                user=db.execute('SELECT max(id) FROM users').fetchone()[0]
                db.execute('INSERT INTO genie_recovery VALUES(?,?,?,?)',(sha256(cookie.encode()).hexdigest(),user,sha256(b'unknown-confirmation').hexdigest(),time.time()+600))
            cls=type(self); cls.proc.terminate(); cls.proc.wait(timeout=10)
            port=cls.url.rsplit(':',1)[1]
            cls.proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',port,'--no-access-log'],env={**os.environ,'TWIGGY_DEV_DB':cls.db,'TWIGGY_MCP_URL':cls.url+'/mcp','TWIGGY_PROVIDER':'demo'},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(100):
                try:
                    if httpx.get(cls.url+'/health',timeout=.3).status_code==200: break
                except httpx.HTTPError: time.sleep(.05)
            else: self.fail('Server did not restart')
            self.assertEqual(self.post(c,'recover')['status'],'UNKNOWN')
            response=c.post('/api/genie/session',json={'diet':'veg','allergens':[],'city':'Pune','budget':500})
            self.assertEqual(response.status_code,409)
            with sqlite3.connect(self.db) as db:
                self.assertEqual(db.execute('select count(*) from orders where user_id=?',(user,)).fetchone()[0],0)

    def test_account_profile_checkout_and_logout(self):
        profile = {'diet':'veg','allergens':['peanut'],'city':'Pune','address':'Test address',
                   'budget':500,'latitude':18.52,'longitude':73.856}
        credentials = {'username':'profile_test','password':'test-only-password'}
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as c:
            self.assertEqual(c.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
            self.assertEqual(c.post('/api/genie/login',json={**credentials,'password':'wrong-test-password'}).status_code,401)
            self.assertEqual(c.post('/api/genie/login',json=credentials).status_code,200)
            self.assertTrue(c.get('/api/genie/state').json()['account'])
            cart = self.post(c,'cart',{'dish_id':'d4'})
            self.assertEqual(cart['cart']['eta_minutes'],14)
            old = self.post(c,'preview')['preview']['review_id']
            self.post(c,'profile',{**profile,'address':'Updated test address'})
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':old})['status'],'REJECTED')
            review = self.post(c,'preview')['preview']['review_id']
            placed = self.post(c,'approve',{'stage':'order','review_id':review})
            self.assertEqual(placed['status'],'OK')
            self.assertEqual(len(c.get('/api/genie/orders').json()['orders']),1)
            self.post(c,'logout')
            self.assertEqual(c.get('/api/genie/orders').status_code,401)
            self.assertEqual(c.post('/api/genie/login',json=credentials).status_code,200)
            self.assertEqual(c.get('/api/genie/orders').json()['orders'][0]['order_id'],placed['order']['order_id'])

    def test_profile_restriction_preserves_cart_for_repair_and_blocks_checkout(self):
        profile={'diet':'veg','allergens':[],'city':'Pune','address':'Test address','budget':1000}
        credentials={'username':'profile_repair_test','password':'test-only-password'}
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as c:
            self.assertEqual(c.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
            self.assertEqual(c.post('/api/genie/login',json=credentials).status_code,200)
            for dish in ('d1','d4'):
                self.assertEqual(self.post(c,'cart',{'dish_id':dish})['result']['status'],'OK')
            review=self.post(c,'preview')['preview']['review_id']
            changed=self.post(c,'profile',{**profile,'allergens':['milk']})
            self.assertFalse(changed['cart_cleared'])
            self.assertTrue(changed['cart_needs_review'])
            cart=c.get('/api/genie/state').json()['cart']
            self.assertFalse(cart['checkout_ready'])
            self.assertEqual({item['dish_id'] for item in cart['items']},{'d1','d4'})
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':review})['status'],'REJECTED')
            self.assertNotEqual(self.post(c,'preview')['status'],'OK')
            self.assertEqual(self.post(c,'cart',{'dish_id':'d1','operation':'remove'})['result']['status'],'OK')
            repaired=c.get('/api/genie/state').json()['cart']
            self.assertEqual([item['dish_id'] for item in repaired['items']],['d4'])
            self.assertEqual(self.post(c,'preview')['status'],'OK')

    def test_usual_order_requires_history_and_revalidates_when_added(self):
        profile = {'diet':'veg', 'allergens':['peanut'], 'city':'Pune',
                   'address':'Test address', 'budget':500}
        credentials = {'username':'usual_fixture', 'password':'test-only-password'}
        with httpx.Client(base_url=self.url, headers={'X-Twiggy-Request':'1'}) as c, closing(self.make_client()) as other:
            self.assertEqual(c.post('/api/genie/signup', json={**credentials, 'profile':profile}).status_code, 202)
            self.assertEqual(c.post('/api/genie/login', json=credentials).status_code, 200)
            self.assertIsNone(c.get('/api/genie/usual').json()['suggestion'])
            self.assertEqual(other.get('/api/genie/usual').status_code, 403)
            for count in range(2):
                self.assertEqual(self.post(c, 'cart', {'dish_id':'d4'})['result']['status'], 'OK')
                self.assertEqual(self.post(c, 'preview')['status'], 'OK')
                self.assertEqual(self.post(c, 'approve', {'stage':'order'})['status'], 'OK')
                suggestion = c.get('/api/genie/usual').json()['suggestion']
                if count == 0:
                    self.assertIsNone(suggestion)
            self.assertEqual((suggestion['dish_id'], suggestion['quantity'], suggestion['count']), ('d4', 1, 2))
            self.assertEqual(len(c.get('/api/genie/orders').json()['orders']), 2)
            self.assertEqual(self.post(c, 'profile', {**profile, 'budget':100})['cart_cleared'], False)
            rejected = self.post(c, 'cart', {'dish_id':suggestion['dish_id'], 'quantity':suggestion['quantity']})
            self.assertEqual(rejected['result']['status'], 'REJECTED')
            self.assertEqual(rejected['cart']['items'], [])
            self.assertEqual(len(c.get('/api/genie/orders').json()['orders']), 2)
            self.post(c, 'profile', profile)
            with sqlite3.connect(self.db) as db:
                original = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            try:
                def set_catalog(change):
                    catalog = json.loads(original)
                    change(catalog[0], next(d for d in catalog[0]['dishes'] if d['id'] == 'd4'))
                    with sqlite3.connect(self.db) as db:
                        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(catalog),))
                for change in (
                    lambda restaurant, dish: restaurant.update(open=False),
                    lambda restaurant, dish: dish.update(available=False),
                    lambda restaurant, dish: dish.update(allergens=None),
                    lambda restaurant, dish: dish.update(price_paise=60000),
                ):
                    set_catalog(change)
                    rejected = self.post(c, 'cart', {'dish_id':'d4', 'quantity':1})
                    self.assertEqual(rejected['result']['status'], 'REJECTED')
                    self.assertEqual(rejected['cart']['items'], [])
            finally:
                with sqlite3.connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (original,))

    def test_expired_account_token_and_password_error_redaction(self):
        from backend import accounts
        options = {'username':'expiry_test','password':'test-only-password',
                   'profile':{'diet':'veg','allergens':[],'city':'Pune','address':'Sandbox','budget':500}}
        accounts.signup(self.db, accounts.Signup(**options))
        _, token, _ = accounts.login(self.db, accounts.Credentials(**options))
        headers = {'Authorization':'Bearer '+token}
        self.assertEqual(httpx.get(self.url+'/api/profile',headers=headers).status_code,200)
        with sqlite3.connect(self.db) as db:
            db.execute('UPDATE account_sessions SET expires_at=0 WHERE token_hash=?',(sha256(token.encode()).hexdigest(),))
        self.assertEqual(httpx.get(self.url+'/api/profile',headers=headers).status_code,401)
        response = httpx.post(self.url+'/api/genie/login',headers={'X-Twiggy-Request':'1'},
                              json={'username':'expiry_test','password':'secret'})
        self.assertEqual(response.status_code,422)
        self.assertNotIn('secret',response.text)

    def test_login_rotates_cookie_and_retires_previous_session(self):
        credentials = {'username':'rotation_test','password':'synthetic-password'}
        profile = {'city':'Pune','address':'Test address','diet':'veg','budget':500,'allergens':[]}
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as browser:
            self.assertEqual(browser.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
            self.assertEqual(browser.post('/api/genie/login',json=credentials).status_code,200)
            previous = browser.cookies.get('twiggy_session')
            self.post(browser,'cart',{'dish_id':'d4'})
            review = self.post(browser,'preview')['preview']['review_id']
            renewed = browser.post('/api/genie/login',json=credentials)
            self.assertEqual(renewed.status_code,200)
            self.assertNotEqual(previous,browser.cookies.get('twiggy_session'))
            with httpx.Client(base_url=self.url,cookies={'twiggy_session':previous},headers={'X-Twiggy-Request':'1'}) as former:
                self.assertEqual(former.get('/api/genie/orders').status_code,410)
                self.assertEqual(former.post('/api/genie/approve',json={'stage':'order','review_id':review}).status_code,410)
            self.assertEqual(browser.get('/api/genie/orders').json()['orders'],[])

    def test_unresolved_placement_blocks_same_account_not_other_account(self):
        profile = {'city':'Pune','address':'Sample address','diet':'veg','budget':500,'allergens':[]}
        first = {'username':'lock_test_a','password':'synthetic-password'}
        second = {'username':'lock_test_b','password':'synthetic-password'}
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as a, httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'}) as b:
            for client, credentials in ((a,first),(b,second)):
                self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
            with sqlite3.connect(self.db) as db:
                user = db.execute('SELECT user_id FROM accounts WHERE username=?', (first['username'],)).fetchone()[0]
                db.execute('INSERT INTO genie_recovery VALUES(?,?,?,?)',(sha256(b'other-browser').hexdigest(),user,sha256(b'pending-preview').hexdigest(),time.time()+600))
            self.post(a,'cart',{'dish_id':'d4'})
            review=self.post(a,'preview')['preview']['review_id']
            blocked=self.post(a,'approve',{'stage':'order','review_id':review})
            self.assertEqual(blocked['status'],'BLOCKED')
            self.assertIn('recovery_expires_at',blocked)
            self.post(b,'cart',{'dish_id':'d4'})
            review=self.post(b,'preview')['preview']['review_id']
            self.assertEqual(self.post(b,'approve',{'stage':'order','review_id':review})['status'],'OK')

    def test_old_review_cannot_approve_a_new_preview(self):
        with closing(self.make_client()) as c:
            self.post(c,'cart',{'dish_id':'d4'})
            old = self.post(c,'preview')['preview']['review_id']
            new = self.post(c,'preview')['preview']['review_id']
            self.assertNotEqual(old,new)
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':old})['status'],'REJECTED')
            self.assertEqual(self.post(c,'approve',{'stage':'order','review_id':new})['status'],'OK')

    def test_model_cannot_call_place_order(self):
        self.assertEqual(asyncio.run(execute_tool(None,'place_order',{'confirmation_id':'anything'}))['status'],'REJECTED')

if __name__=='__main__': unittest.main()
