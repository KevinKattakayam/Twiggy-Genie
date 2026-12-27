"""Bounded PostgreSQL replacement review and transaction tests."""
import os
import unittest
from hashlib import sha256
from uuid import uuid4
from backend.tests import test_postgres_catalog_v21 as fixture


@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class PostgresReplacementTests(unittest.TestCase):
    setUp=fixture.PostgresCanonicalImport.setUp
    tearDown=fixture.PostgresCanonicalImport.tearDown
    write=fixture.PostgresCanonicalImport.write
    cli=fixture.PostgresCanonicalImport.cli

    def prepare(self):
        from backend import postgres_app_storage as store
        from backend.app import ProfileIn
        self.dishes.extend([
            {'id':'plate-77','venue':'venue-91','name':'Millet savory','kind':'veg','price':10003,'allergens':[],'spice':1,'available':True,'jain':True},
            {'id':'plate-88','venue':'venue-91','name':'Herb side','kind':'veg','price':8001,'allergens':[],'spice':2,'available':True,'jain':True},
        ])
        self.write();result=self.cli();self.assertEqual(result.returncode,0,result.stderr)
        store.setup([], 'unfamiliar-source')
        token=store.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Newborough',budget=1000))
        uid=store.token_profile(token)['id'];digest=sha256(token.encode()).hexdigest()
        store.add(uid,digest,'plate-53',1,uuid4().hex,0)
        store.add(uid,digest,'plate-88',1,uuid4().hex,1)
        return store,uid,digest

    def test_review_apply_idempotency_and_isolation(self):
        from backend import postgres_replacements as repair
        store,uid,digest=self.prepare();session='session-A'
        result=repair.review(uid,digest,session,'plate-53',2,{'lower_price':True,'lower_spice':False,'cuisine':''})
        choice=next(x for x in result['proposals'] if x['review']['targeted_replacement']['candidate_dish_id']=='plate-77')
        self.assertEqual({x['dish_id'] for x in store.cart(uid,digest)['items']},{'plate-53','plate-88'})
        with self.assertRaises(store.Rejected):repair.acquire(uid,digest,'session-B',choice['proposal_id'])
        lease=repair.acquire(uid,digest,session,choice['proposal_id']);repair.renew(uid,digest,session,choice['proposal_id'],lease)
        self.assertFalse(repair.apply(uid,digest,session,choice['proposal_id'],lease)['replayed'])
        replay=repair.acquire(uid,digest,session,choice['proposal_id'])
        self.assertTrue(repair.apply(uid,digest,session,choice['proposal_id'],replay)['replayed'])
        cart=store.cart(uid,digest);self.assertEqual({x['dish_id'] for x in cart['items']},{'plate-77','plate-88'})
        self.assertEqual(cart['total_paise'],18004)

    def test_stale_cart_and_catalog_rejected(self):
        from backend import postgres_replacements as repair
        store,uid,digest=self.prepare();session='session-A'
        choice=repair.review(uid,digest,session,'plate-53',2,{})['proposals'][0]['proposal_id']
        store.edit(uid,digest,'plate-88',2,'set',uuid4().hex,2)
        with self.assertRaises(store.Rejected):repair.apply(uid,digest,session,choice,repair.acquire(uid,digest,session,choice))
        choice=repair.review(uid,digest,session,'plate-53',3,{})['proposals'][0]['proposal_id']
        self.dishes[0]['price']=14001;self.write()
        self.assertEqual(self.cli('--expected-source','unfamiliar-source','--expected-revision','1').returncode,0)
        with self.assertRaises(store.Rejected):repair.apply(uid,digest,session,choice,repair.acquire(uid,digest,session,choice))
        self.assertEqual({x['dish_id'] for x in store.cart(uid,digest)['items']},{'plate-53','plate-88'})

    def test_revoked_or_different_bearer_cannot_apply(self):
        from backend import postgres_replacements as repair
        from backend.app import ProfileIn
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();session='session-A'
        proposal=repair.review(uid,digest,session,'plate-53',2,{})['proposals'][0]['proposal_id']
        other=store.issue_eval(ProfileIn(diet='veg',allergens=[],city='Newborough',budget=1000))
        with self.assertRaises(store.Rejected):repair.acquire(uid,sha256(other.encode()).hexdigest(),session,proposal)
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.tokens SET revoked=TRUE WHERE token_hash=$1',(digest,))
        with self.assertRaises(store.Rejected):repair.acquire(uid,digest,session,proposal)

    def test_reviewed_quantity_and_removal_preserve_other_items_and_fence_stale(self):
        from backend import postgres_replacements as repair
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();session='session-A'
        review=repair.review_edit(uid,digest,session,'plate-53',2,'set',2)
        proposal=review['proposals'][0]['proposal_id']
        self.assertEqual({i['dish_id']:i['quantity'] for i in store.cart(uid,digest)['items']},{'plate-53':1,'plate-88':1})
        first=repair.acquire(uid,digest,session,proposal)
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET lease_expires_at=0 WHERE workflow_id=$1',(proposal,))
        second=repair.acquire(uid,digest,session,proposal)
        with self.assertRaises(store.Rejected):repair.apply(uid,digest,session,proposal,first)
        self.assertEqual(repair.apply(uid,digest,session,proposal,second)['status'],'OK')
        self.assertEqual({i['dish_id']:i['quantity'] for i in store.cart(uid,digest)['items']},{'plate-53':2,'plate-88':1})
        removal=repair.review_edit(uid,digest,session,'plate-53',3,'remove',None)['proposals'][0]['proposal_id']
        with self.assertRaises(store.Rejected):repair.acquire(uid,digest,'other-session',removal)
        repair.apply(uid,digest,session,removal,repair.acquire(uid,digest,session,removal))
        self.assertEqual({i['dish_id']:i['quantity'] for i in store.cart(uid,digest)['items']},{'plate-88':1})

    def test_competing_review_and_cart_edit_commit_at_most_one(self):
        import threading
        from backend import postgres_replacements as repair
        store,uid,digest=self.prepare();session='session-A'
        proposal=repair.review(uid,digest,session,'plate-53',2,{})['proposals'][0]['proposal_id']
        lease=repair.acquire(uid,digest,session,proposal);barrier=threading.Barrier(2);out={}
        def replacement():
            barrier.wait()
            try:repair.apply(uid,digest,session,proposal,lease);out['review']=True
            except store.Rejected:out['review']=False
        def edit():
            barrier.wait()
            try:store.edit(uid,digest,'plate-88',2,'set',uuid4().hex,2);out['edit']=True
            except store.Rejected:out['edit']=False
        threads=[threading.Thread(target=replacement),threading.Thread(target=edit)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(sum(out.values()),1)
        self.assertEqual(store.cart(uid,digest)['cart_version'],3)

    def test_expired_and_cancelled_leases_cannot_commit(self):
        from backend import postgres_replacements as repair
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();session='session-A'
        proposal=repair.review(uid,digest,session,'plate-53',2,{})['proposals'][0]['proposal_id']
        first=repair.acquire(uid,digest,session,proposal)
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET lease_expires_at=0 WHERE workflow_id=$1',(proposal,))
        second=repair.acquire(uid,digest,session,proposal);self.assertGreater(second['fence'],first['fence'])
        with self.assertRaises(store.Rejected):repair.apply(uid,digest,session,proposal,first)
        repair.decline(uid,digest,session,proposal)
        with self.assertRaises(store.Rejected):repair.apply(uid,digest,session,proposal,second)
        self.assertEqual(store.cart(uid,digest)['cart_version'],2)

    def test_controlled_provider_to_review_checkout_and_cancel(self):
        import json,socket,threading,time
        from unittest.mock import AsyncMock,patch
        import httpx,uvicorn
        from backend import app,genie
        from backend.tests.test_postgres_provider_search_v21 import model
        self.dishes.extend([{'id':'plate-77','venue':'venue-91','name':'Millet savory','kind':'veg','price':10003,'allergens':[],'spice':1,'available':True,'jain':True},
                            {'id':'plate-88','venue':'venue-91','name':'Herb side','kind':'veg','price':8001,'allergens':[],'spice':2,'available':True,'jain':True}])
        self.write();self.assertEqual(self.cli().returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        provider=AsyncMock(side_effect=[(model({'food_query':'Lentil','unsupported':False}),{}),
            (model({'target_dish_id':'plate-53','operation':'set','quantity':2},'review_cart_edit'),{}),
            (model({'target_dish_id':'plate-53','lower_price':True},'review_cart_replacement'),{})])
        env={'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_CATALOG_SOURCE':'unfamiliar-source',
             'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-model',
             'TWIGGY_DEV_DB':str(self.root/'must-not-exist.sqlite')}
        config=uvicorn.Config(app.app,host='127.0.0.1',port=port,log_level='error',access_log=False,ws='none')
        server=uvicorn.Server(config);thread=threading.Thread(target=server.run,daemon=True)
        with patch.dict(os.environ,env),patch.object(genie,'MCP_URL',url+'/mcp'),patch.object(genie,'resilient_groq_complete',provider):
            thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    if not thread.is_alive():self.fail('PostgreSQL application did not start')
                    time.sleep(.1)
                else:self.fail('PostgreSQL application did not become ready')
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) as client:
                    credentials={'username':'v22'+uuid4().hex[:16],'password':'synthetic-password-12345'}
                    profile={'diet':'veg','allergens':['peanut'],'city':'Newborough','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    self.assertIn('confirm search',client.post('/api/genie/chat',json={'message':'Find Lentil'}).text)
                    found=client.post('/api/genie/chat',json={'message':'confirm search'}).text
                    self.assertIn('event: recommendations',found);self.assertIn('plate-53',found)
                    for ident in ('plate-53','plate-88'):
                        state=client.get('/api/genie/state').json()
                        response=client.post('/api/genie/cart',json={'dish_id':ident,'quantity':1,'operation':'add','operation_id':uuid4().hex,'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']})
                        self.assertEqual(response.json()['result']['status'],'OK',response.text)
                    state=client.get('/api/genie/state').json()
                    response=client.post('/api/genie/chat',json={'message':'Make my earlier plate quantity two'}).text
                    event=next(x for x in response.split('\n\n') if x.startswith('event: cart_edit_review\n'))
                    proposal=json.loads(event.split('\ndata: ',1)[1])['proposals'][0]
                    self.assertEqual(client.get('/api/genie/state').json()['cart'],state['cart'])
                    edited=client.post('/api/genie/proposals/apply',json={'proposal_id':proposal['proposal_id']}).json()
                    self.assertEqual(edited['status'],'OK',edited)
                    self.assertEqual({i['dish_id']:i['quantity'] for i in edited['cart']['items']},{'plate-53':2,'plate-88':1})
                    response=client.post('/api/genie/chat',json={'message':'Please replace the previous plate with a cheaper option'}).text
                    chunks=response.split('\n\n');event=next(x for x in chunks if x.startswith('event: replacement_review\n'))
                    review=json.loads(event.split('\ndata: ',1)[1]);choice=next(p for p in review['proposals'] if p['review']['targeted_replacement']['candidate_dish_id']=='plate-77')
                    self.assertEqual({i['dish_id'] for i in client.get('/api/genie/state').json()['cart']['items']},{'plate-53','plate-88'})
                    applied=client.post('/api/genie/proposals/apply',json={'proposal_id':choice['proposal_id']}).json()
                    self.assertEqual(applied['status'],'OK',applied)
                    self.assertEqual({i['dish_id'] for i in applied['cart']['items']},{'plate-77','plate-88'})
                    self.assertEqual(applied['cart']['total_paise'],28007)
                    preview=client.post('/api/genie/preview',json={}).json();self.assertEqual(preview['status'],'OK',preview)
                    order=client.post('/api/genie/approve',json={'stage':'order','review_id':preview['preview']['review_id']}).json()
                    self.assertEqual(order['status'],'OK',order);order_id=order['order']['order_id']
                    self.assertEqual(client.post('/api/genie/order/track',json={'order_id':order_id}).json()['status'],'OK')
                    self.assertEqual(client.post('/api/genie/order/cancel',json={'order_id':order_id}).json()['data']['state'],'CANCELLED')
                    self.assertFalse((self.root/'must-not-exist.sqlite').exists())
            finally:
                server.should_exit=True;thread.join(timeout=10);self.assertFalse(thread.is_alive())

if __name__=='__main__':unittest.main()
