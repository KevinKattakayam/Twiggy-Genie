"""Disposable PostgreSQL continuation: current authority and prior-worker fencing."""
import os
import unittest
from hashlib import sha256
from uuid import uuid4
from backend.tests import test_postgres_replacements_v22 as fixtures



@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class ContinuationTests(unittest.TestCase):
    setUp=fixtures.PostgresReplacementTests.setUp
    tearDown=fixtures.PostgresReplacementTests.tearDown
    write=fixtures.PostgresReplacementTests.write
    cli=fixtures.PostgresReplacementTests.cli
    prepare=fixtures.PostgresReplacementTests.prepare

    def new_token(self,uid):
        from backend.postgres_workflow_pilot import connection
        digest=sha256(uuid4().hex.encode()).hexdigest()
        with connection(self.dsn) as db:
            db.params('INSERT INTO twiggy_app_v1.tokens(token_hash,user_id) VALUES($1,$2)',(digest,uid))
        return digest

    def test_fresh_session_fences_old_worker_and_regenerates_current_review(self):
        from backend import postgres_review_checkpoint as checkpoints, postgres_replacements as reviews
        store,uid,digest=self.prepare()
        proposal=reviews.review_edit(uid,digest,'old-session','plate-53',2,'set',2)['proposals'][0]['proposal_id']
        checkpoint=checkpoints.capture(uid,digest,'old-session','cart_edit',proposal)
        lease=reviews.acquire(uid,digest,'old-session',proposal)
        new_digest=self.new_token(uid)
        store.edit(uid,new_digest,'plate-88',2,'set',uuid4().hex,2)
        saved=checkpoints.prepare(uid,new_digest,checkpoint['checkpoint_id'],1)
        self.assertTrue(saved['state_changed']);self.assertEqual(saved['cart_version'],3)
        with self.assertRaises(store.Rejected):reviews.apply(uid,digest,'old-session',proposal,lease)
        intent=saved['intent']
        fresh=reviews.review_edit(uid,new_digest,'new-session',intent['target'],saved['cart_version'],intent['operation'],intent['quantity'])['proposals'][0]['proposal_id']
        self.assertNotEqual(fresh,proposal)
        checkpoints.close(uid,new_digest,checkpoint['checkpoint_id'],1)
        reviews.apply(uid,new_digest,'new-session',fresh,reviews.acquire(uid,new_digest,'new-session',fresh))
        self.assertEqual({i['dish_id']:i['quantity'] for i in store.cart(uid,new_digest)['items']},{'plate-53':2,'plate-88':2})
        self.assertEqual(checkpoints.list_owner(uid,new_digest),[])

    def test_applied_prior_review_never_replayed(self):
        from backend import postgres_review_checkpoint as checkpoints, postgres_replacements as reviews
        store,uid,digest=self.prepare()
        proposal=reviews.review_edit(uid,digest,'old-session','plate-53',2,'remove',None)['proposals'][0]['proposal_id']
        checkpoint=checkpoints.capture(uid,digest,'old-session','cart_edit',proposal)
        reviews.apply(uid,digest,'old-session',proposal,reviews.acquire(uid,digest,'old-session',proposal))
        with self.assertRaises(store.Rejected):checkpoints.prepare(uid,self.new_token(uid),checkpoint['checkpoint_id'],1)
        self.assertEqual({i['dish_id'] for i in store.cart(uid,digest)['items']},{'plate-88'})

    def test_owner_session_isolation_and_retry_after_fence(self):
        from backend import postgres_review_checkpoint as checkpoints, postgres_replacements as reviews
        from backend.app import ProfileIn
        store,uid,digest=self.prepare()
        proposal=reviews.review(uid,digest,'old-session','plate-53',2,{'lower_price':True})['proposals'][0]['proposal_id']
        with self.assertRaises(store.Rejected):checkpoints.capture(uid,digest,'other-session','targeted_repair',proposal)
        saved=checkpoints.capture(uid,digest,'old-session','targeted_repair',proposal)
        other=store.issue_eval(ProfileIn(diet='veg',allergens=[],city='Newborough',budget=1000))
        other_uid=store.token_profile(other)['id'];other_digest=sha256(other.encode()).hexdigest()
        with self.assertRaises(store.Rejected):checkpoints.prepare(other_uid,other_digest,saved['checkpoint_id'],1)
        first=checkpoints.prepare(uid,digest,saved['checkpoint_id'],1)
        second=checkpoints.prepare(uid,digest,saved['checkpoint_id'],1)
        self.assertEqual(first,second);self.assertEqual(first['intent']['filters'],{'lower_price':True})
        with self.assertRaises(store.Rejected):checkpoints.prepare(uid,digest,saved['checkpoint_id'],2)
        checkpoints.close(uid,digest,saved['checkpoint_id'],1)
        with self.assertRaises(store.Rejected):checkpoints.prepare(uid,digest,saved['checkpoint_id'],1)

    def test_changed_catalog_is_reported_and_legacy_review_is_not_guessed(self):
        from backend import postgres_review_checkpoint as checkpoints, postgres_replacements as reviews
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare()
        proposal=reviews.review(uid,digest,'old-session','plate-53',2,{'lower_price':True})['proposals'][0]['proposal_id']
        checkpoint=checkpoints.capture(uid,digest,'old-session','targeted_repair',proposal)
        self.dishes[0]['price']=14001;self.write()
        self.assertEqual(self.cli('--expected-source','unfamiliar-source','--expected-revision','1').returncode,0)
        self.assertTrue(checkpoints.prepare(uid,digest,checkpoint['checkpoint_id'],1)['state_changed'])
        other=reviews.review_edit(uid,digest,'old-session','plate-88',2,'remove',None)['proposals'][0]['proposal_id']
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.reviewed_replacements_v1 SET review_intent=NULL WHERE proposal_id=$1',(other,))
        with self.assertRaises(store.Rejected):checkpoints.capture(uid,digest,'old-session','cart_edit',other)

    def test_revoked_current_token_and_recovery_epoch_fail_closed(self):
        from backend import postgres_review_checkpoint as checkpoints, postgres_replacements as reviews
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare()
        proposal=reviews.review_edit(uid,digest,'old-session','plate-53',2,'remove',None)['proposals'][0]['proposal_id']
        checkpoint=checkpoints.capture(uid,digest,'old-session','cart_edit',proposal)
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.tokens SET revoked=TRUE WHERE token_hash=$1',(digest,))
        with self.assertRaises(store.Rejected):checkpoints.prepare(uid,digest,checkpoint['checkpoint_id'],1)
        new_digest=self.new_token(uid)
        with connection(self.dsn) as db:db.static('UPDATE twiggy_app_v1.recovery SET epoch=2 WHERE singleton=TRUE')
        with self.assertRaises(store.Rejected):checkpoints.prepare(uid,new_digest,checkpoint['checkpoint_id'],1)

    def test_customer_http_review_survives_logout_with_fresh_approval(self):
        import socket,threading,time
        from unittest.mock import patch
        import httpx,uvicorn
        from backend import app,genie
        self.dishes.append({'id':'plate-77','venue':'venue-91','name':'Millet savory','kind':'veg','price':10003,'allergens':[],'spice':1,'available':True,'jain':True})
        self.write();self.assertEqual(self.cli().returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        env={'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_CATALOG_SOURCE':'unfamiliar-source',
             'TWIGGY_PROVIDER':'deterministic','TWIGGY_DEV_DB':str(self.root/'must-not-exist.sqlite')}
        server=uvicorn.Server(uvicorn.Config(app.app,host='127.0.0.1',port=port,log_level='error',access_log=False,ws='none'))
        thread=threading.Thread(target=server.run,daemon=True)
        with patch.dict(os.environ,env),patch.object(genie,'MCP_URL',url+'/mcp'):
            thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    if not thread.is_alive():self.fail('PostgreSQL application did not start')
                    time.sleep(.1)
                else:self.fail('PostgreSQL application did not become ready')
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) as client:
                    credentials={'username':'v24'+uuid4().hex[:16],'password':'synthetic-password-12345'}
                    profile={'diet':'veg','allergens':['peanut'],'city':'Newborough','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    state=client.get('/api/genie/state').json()
                    result=client.post('/api/genie/cart',json={'dish_id':'plate-53','quantity':1,'operation':'add','operation_id':uuid4().hex,'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']}).json()
                    self.assertEqual(result['result']['status'],'OK',result)
                    state=client.get('/api/genie/state').json()
                    response=client.post('/api/genie/cart/replacement-review',json={'target_dish_id':'plate-53','expected_cart_version':state['cart']['cart_version'],'lower_price':True})
                    self.assertEqual(response.status_code,200,response.text)
                    proposal=response.json()['proposals'][0]['proposal_id']
                    saved=client.post('/api/genie/cart-review-checkpoints',json={'kind':'targeted_repair','proposal_id':proposal})
                    self.assertEqual(saved.status_code,200,saved.text);checkpoint=saved.json()
                    self.assertEqual(client.post('/api/genie/logout',json={}).status_code,200)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    listed=client.get('/api/genie/cart-review-checkpoints').json()['reviews']
                    self.assertEqual([x['checkpoint_id'] for x in listed],[checkpoint['checkpoint_id']])
                    resumed=client.post('/api/genie/cart-review-checkpoints/'+checkpoint['checkpoint_id']+'/resume',json={'expected_revision':checkpoint['revision']})
                    self.assertEqual(resumed.status_code,200,resumed.text)
                    self.assertFalse(resumed.json()['prior_approval_restored'])
                    fresh=resumed.json()['result']['proposals'][0]['proposal_id'];self.assertNotEqual(fresh,proposal)
                    self.assertEqual(client.get('/api/genie/state').json()['cart']['items'][0]['dish_id'],'plate-53')
                    applied=client.post('/api/genie/proposals/apply',json={'proposal_id':fresh}).json()
                    self.assertEqual(applied['status'],'OK',applied)
                    self.assertEqual(applied['cart']['items'][0]['dish_id'],'plate-77')
                    self.assertFalse((self.root/'must-not-exist.sqlite').exists())
            finally:
                server.should_exit=True;thread.join(timeout=10);self.assertFalse(thread.is_alive())

    def test_process_restart_requires_reauthentication_and_fresh_review(self):
        import socket,subprocess,sys,time
        import httpx
        self.dishes.append({'id':'plate-77','venue':'venue-91','name':'Millet savory','kind':'veg','price':10003,'allergens':[],'spice':1,'available':True,'jain':True})
        self.write();self.assertEqual(self.cli().returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        env={**os.environ,'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_CATALOG_SOURCE':'unfamiliar-source',
             'TWIGGY_PROVIDER':'deterministic','TWIGGY_MCP_URL':url+'/mcp','TWIGGY_DEV_DB':str(self.root/'must-not-exist.sqlite')}
        process=None
        def start():
            child=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--log-level','error','--ws','none'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            for _ in range(150):
                if child.poll() is not None:self.fail('PostgreSQL application exited during startup: '+child.stderr.read().decode(errors='replace')[-3000:])
                try:
                    if httpx.get(url+'/health',timeout=.3,trust_env=False).status_code==200:return child
                except httpx.HTTPError:pass
                time.sleep(.1)
            child.terminate();child.wait(timeout=10);self.fail('PostgreSQL application did not become ready')
        try:
            process=start()
            with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) as client:
                credentials={'username':'restart'+uuid4().hex[:12],'password':'synthetic-password-12345'}
                profile={'diet':'veg','allergens':['peanut'],'city':'Newborough','budget':1000,'address':'Synthetic'}
                self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                state=client.get('/api/genie/state').json()
                result=client.post('/api/genie/cart',json={'dish_id':'plate-53','quantity':1,'operation':'add','operation_id':uuid4().hex,'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']}).json()
                self.assertEqual(result['result']['status'],'OK',result)
                state=client.get('/api/genie/state').json()
                review=client.post('/api/genie/cart/replacement-review',json={'target_dish_id':'plate-53','expected_cart_version':state['cart']['cart_version'],'lower_price':True}).json()
                original=review['proposals'][0]['proposal_id']
                saved=client.post('/api/genie/cart-review-checkpoints',json={'kind':'targeted_repair','proposal_id':original}).json()
                process.terminate();process.wait(timeout=10);process=start()
                self.assertEqual(client.get('/api/genie/cart-review-checkpoints').status_code,410)
                self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                self.assertEqual(client.get('/api/genie/cart-review-checkpoints').json()['reviews'][0]['checkpoint_id'],saved['checkpoint_id'])
                resumed=client.post('/api/genie/cart-review-checkpoints/'+saved['checkpoint_id']+'/resume',json={'expected_revision':saved['revision']})
                self.assertEqual(resumed.status_code,200,resumed.text)
                fresh=resumed.json()['result']['proposals'][0]['proposal_id']
                self.assertNotEqual(original,fresh);self.assertFalse(resumed.json()['prior_approval_restored'])
                self.assertEqual(client.get('/api/genie/state').json()['cart']['items'][0]['dish_id'],'plate-53')
                applied=client.post('/api/genie/proposals/apply',json={'proposal_id':fresh}).json()
                self.assertEqual(applied['status'],'OK',applied)
                self.assertEqual(applied['cart']['items'][0]['dish_id'],'plate-77')
                self.assertFalse((self.root/'must-not-exist.sqlite').exists())
        finally:
            if process and process.poll() is None:process.terminate();process.wait(timeout=10)
