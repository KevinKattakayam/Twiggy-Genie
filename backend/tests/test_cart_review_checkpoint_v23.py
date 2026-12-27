"""A saved review becomes a fresh proposal, never a replay or approval."""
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


class CartReviewCheckpointTest(unittest.TestCase):
    def setUp(self):
        from hashlib import sha256
        from backend.tests.test_targeted_repair_v20 import TargetedRepairTest
        from backend.dev_api import connect
        TargetedRepairTest.setUp(self)
        self.bearer=sha256(b'synthetic-session-bearer').hexdigest()
        with connect(self.db) as db:db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,1)',(self.bearer,))
    def tearDown(self):
        from backend.tests.test_targeted_repair_v20 import TargetedRepairTest
        TargetedRepairTest.tearDown(self)

    def test_supported_intents_are_owner_bound_and_require_fresh_review(self):
        from backend import cart_review_checkpoint as checkpoints,commerce,proposals
        from backend.dev_api import connect
        requests=[('cart_edit',{'target':'sun','cart_edit':{'operation':'set','quantity':2}}),
                  ('targeted_repair',{'target':'sun','targeted_filters':{'lower_price':True}}),
                  ('conversational_requirements',{'order_restrictions':{'request_allergens':['sesame'],'budget_scope':'food_subtotal','budget_paise':70000}})]
        for kind,kwargs in requests:
            result=proposals.create(self.db,1,kind,**kwargs);token=result['proposals'][0]['proposal_id']
            saved=checkpoints.capture(self.db,1,kind,token,bearer_digest=self.bearer)
            with self.assertRaises(commerce.Rejected):checkpoints.inspect(self.db,2,saved['checkpoint_id'],1,bearer_digest=self.bearer)
            with connect(self.db) as db:db.execute('UPDATE users SET budget=budget+1 WHERE id=1')
            info=checkpoints.inspect(self.db,1,saved['checkpoint_id'],1,bearer_digest=self.bearer)
            self.assertTrue(info['state_changed']);self.assertEqual(info['kind'],kind)
            self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(self.db,1,self.catalog)['items']},{'sun':1,'fern':1})
            checkpoints.close(self.db,1,saved['checkpoint_id'],1,bearer_digest=self.bearer)
            with self.assertRaises(commerce.Rejected):checkpoints.inspect(self.db,1,saved['checkpoint_id'],1,bearer_digest=self.bearer)

    def test_revocation_and_unresolved_prior_outcome_fail_closed(self):
        from backend import cart_review_checkpoint as checkpoints,commerce,proposals
        from backend.dev_api import connect
        token=proposals.create(self.db,1,'cart_edit',target='sun',cart_edit={'operation':'remove','quantity':None})['proposals'][0]['proposal_id']
        saved=checkpoints.capture(self.db,1,'cart_edit',token,bearer_digest=self.bearer)
        with connect(self.db) as db:db.execute('INSERT INTO contract_attempts(user_id,proposal_hash,expires_at,outcome) VALUES(?,?,?,NULL)',(1,'pending-operation',time.time()+60))
        with self.assertRaises(commerce.Rejected):checkpoints.inspect(self.db,1,saved['checkpoint_id'],1,bearer_digest=self.bearer)
        with connect(self.db) as db:
            db.execute('DELETE FROM contract_attempts WHERE user_id=1');db.execute('DELETE FROM tokens WHERE token_hash=?',(self.bearer,))
        with self.assertRaises(commerce.Rejected):checkpoints.list_owner(self.db,1,bearer_digest=self.bearer)
        with self.assertRaises(commerce.Rejected):checkpoints.inspect(self.db,1,saved['checkpoint_id'],1,bearer_digest=self.bearer)


class CartReviewCheckpointHTTPTest(unittest.TestCase):
    def test_reauthentication_restart_and_changed_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            database=str(Path(directory)/'catalog.sqlite3')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'demo','UVICORN_WS':'none','NO_PROXY':'127.0.0.1,localhost'}
            clients=[];process=None
            def start():
                server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if server.poll() is not None:self.fail('Synthetic application exited.')
                    try:
                        if httpx.get(url+'/health',timeout=.3).status_code==200:return server
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                server.terminate();server.wait(timeout=10);self.fail('Synthetic application unavailable.')
            try:
                process=start()
                clients=[httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for _ in range(2)]
                profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Synthetic'}
                credentials=[{'username':'saved_review_owner','password':'synthetic-password-only'}, {'username':'saved_review_other','password':'synthetic-password-only'}]
                for client,account in zip(clients,credentials):
                    self.assertEqual(client.post('/api/genie/signup',json={**account,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=account).status_code,200)
                owner,other=clients
                for dish in ('d1','d4'):
                    result=owner.post('/api/genie/cart',json={'dish_id':dish});self.assertEqual(result.json()['result']['status'],'OK',result.text)
                before=owner.get('/api/genie/state').json()['cart']
                review=owner.post('/api/genie/cart/replacement-review',json={'target_dish_id':'d1','expected_cart_version':before['cart_version'],'lower_price':True})
                self.assertEqual(review.status_code,200,review.text);proposal=review.json()['proposals'][0]
                response=owner.post('/api/genie/cart-review-checkpoints',json={'kind':'targeted_repair','proposal_id':proposal['proposal_id']})
                self.assertEqual(response.status_code,200,response.text);saved=response.json();ident=saved['checkpoint_id']
                self.assertEqual(owner.get('/api/genie/state').json()['cart'],before)
                self.assertEqual(other.get('/api/genie/cart-review-checkpoints').json()['reviews'],[])
                self.assertEqual(other.post(f'/api/genie/cart-review-checkpoints/{ident}/resume',json={'expected_revision':1}).status_code,409)
                self.assertEqual(owner.post('/api/genie/logout',json={}).status_code,200)
                process.terminate();process.wait(timeout=10);process=None
                with sqlite3.connect(database) as db:
                    catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    next(d for restaurant in catalog for d in restaurant['dishes'] if d['id']=='d4')['price_paise']=20101
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,sort_keys=True,separators=(',',':')),));db.commit()
                process=start();self.assertEqual(owner.post('/api/genie/login',json=credentials[0]).status_code,200)
                listed=owner.get('/api/genie/cart-review-checkpoints').json()['reviews'];self.assertEqual(len(listed),1)
                self.assertNotIn(proposal['proposal_id'],json.dumps(listed))
                result=owner.post(f'/api/genie/cart-review-checkpoints/{ident}/resume',json={'expected_revision':1})
                self.assertEqual(result.status_code,200,result.text);fresh=result.json()
                self.assertTrue(fresh['state_changed']);self.assertFalse(fresh['prior_approval_restored'])
                self.assertEqual({i['dish_id']:i['quantity'] for i in owner.get('/api/genie/state').json()['cart']['items']},{'d1':1,'d4':1})
                current=fresh['result']['proposals'][0]
                applied=owner.post('/api/genie/proposals/apply',json={'proposal_id':current['proposal_id']})
                self.assertEqual(applied.json()['status'],'OK',applied.text)
                self.assertEqual({i['dish_id']:i['quantity'] for i in applied.json()['cart']['items']},{'d4':2})
                self.assertEqual(applied.json()['cart']['constraints'],before['constraints'])
                self.assertEqual(owner.post(f'/api/genie/cart-review-checkpoints/{ident}/resume',json={'expected_revision':1}).status_code,409)
            finally:
                for client in clients:client.close()
                if process:
                    process.terminate()
                    try:process.wait(timeout=10)
                    except subprocess.TimeoutExpired:process.kill();process.wait()


if __name__=='__main__':unittest.main()
