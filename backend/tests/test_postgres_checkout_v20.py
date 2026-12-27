"""Actual PostgreSQL Genie checkout and recovery, disposable DB only."""
import os
import threading
import unittest
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4
import httpx
from backend.tests import test_postgres_application_v12 as fixture


@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class PostgreSQLGenieCheckout(unittest.TestCase):
    setUp=fixture.PostgreSQLApplicationTest.setUp
    tearDown=fixture.PostgreSQLApplicationTest.tearDown
    start=fixture.PostgreSQLApplicationTest.start
    stop=fixture.PostgreSQLApplicationTest.stop

    def account(self,client,budget=5000):
        credentials={'username':'v20'+uuid4().hex[:20],'password':'synthetic-password-12345'}
        profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':budget,'address':'Synthetic'}
        self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
        return credentials,client.get('/api/genie/state').json()

    def add(self,c,state,quantity=1):
        data={'dish_id':'d4','quantity':quantity,'operation':'add','operation_id':uuid4().hex,
              'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']}
        response=c.post('/api/genie/cart',json=data)
        self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['result']['status'],'OK')

    def test_customer_checkout_is_owner_bound_and_requires_explicit_approval(self):
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as c, httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as other:
            _,state=self.account(c);self.account(other);self.add(c,state)
            preview=c.post('/api/genie/preview',json={}).json();self.assertEqual(preview['status'],'OK')
            review=preview['preview']['review_id']
            self.assertNotIn('confirmation_id',preview['preview'])
            denied=other.post('/api/genie/approve',json={'stage':'order','review_id':review}).json()
            self.assertEqual(denied['status'],'REJECTED')
            forged=c.post('/api/genie/approve',json={'stage':'order','review_id':'wrong'}).json()
            self.assertEqual(forged['status'],'REJECTED')
            result=c.post('/api/genie/approve',json={'stage':'order','review_id':review}).json()
            self.assertEqual(result['status'],'OK',result);order=result['order']['order_id']
            self.assertEqual(c.post('/api/genie/approve',json={'stage':'order','review_id':review}).json()['status'],'REJECTED')
            self.assertEqual(c.post('/api/genie/order/track',json={'order_id':order}).json()['status'],'OK')
            self.assertNotEqual(other.post('/api/genie/order/track',json={'order_id':order}).json()['status'],'OK')
            cancelled=c.post('/api/genie/order/cancel',json={'order_id':order}).json()
            self.assertEqual(cancelled['data']['state'],'CANCELLED')
            self.assertFalse(os.path.exists(self.db),'SQLite must not be created')

    def test_high_value_requires_second_approval_and_stale_confirmation_rejected(self):
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as c:
            _,state=self.account(c);self.add(c,state,11)
            preview=c.post('/api/genie/preview',json={}).json();self.assertTrue(preview['preview']['high_value_acknowledgement_required'])
            first=preview['preview']['review_id']
            again=c.post('/api/genie/approve',json={'stage':'order','review_id':first}).json()
            self.assertEqual(again['approval'],'AWAITING_HIGH_VALUE_APPROVAL')
            self.assertNotEqual(first,again['preview']['review_id'])
            self.assertEqual(c.post('/api/genie/approve',json={'stage':'high_value','review_id':first}).json()['status'],'REJECTED')
            done=c.post('/api/genie/approve',json={'stage':'high_value','review_id':again['preview']['review_id']}).json()
            self.assertEqual(done['status'],'OK',done)

    def test_other_session_cart_change_invalidates_review(self):
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as c, httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as other:
            credentials,state=self.account(c);self.add(c,state)
            preview=c.post('/api/genie/preview',json={}).json();review=preview['preview']['review_id']
            self.assertEqual(other.post('/api/genie/login',json=credentials).status_code,200)
            other_state=other.get('/api/genie/state').json()
            changed=other.post('/api/genie/cart',json={'dish_id':'d4','quantity':2,'operation':'set',
                'operation_id':uuid4().hex,'expected_cart_version':other_state['cart']['cart_version'],
                'cart_scope':other_state['cart_scope']})
            self.assertEqual(changed.json()['result']['status'],'OK')
            result=c.post('/api/genie/approve',json={'stage':'order','review_id':review}).json()
            self.assertEqual(result['status'],'REJECTED',result)
            self.assertEqual(c.get('/api/genie/state').json()['cart']['items'][0]['quantity'],2)

    def test_restart_recovers_and_fences_an_undispatched_order(self):
        from backend import postgres_app_storage as store,postgres_genie_checkout as recovery
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as c:
            credentials,state=self.account(c);self.add(c,state)
            # This simulates the crash immediately after dispatch was journalled.
            with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
                auth=store.login(type('Login',(),credentials)());uid,token,_=auth;digest=sha256(token.encode()).hexdigest()
                raw=store.preview(uid,digest)['confirmation_id'];recovery.prepare(uid,digest,raw,'synthetic-review-identity','synthetic-session-identity')
                with self.assertRaises(store.Rejected):store.add(uid,digest,'d4',1,uuid4().hex,store.cart(uid,digest)['cart_version'])
            self.stop();self.start();self.assertEqual(c.post('/api/genie/login',json=credentials).status_code,200)
            self.assertEqual(c.get('/api/genie/state').json()['approval'],'PLACEMENT_UNKNOWN')
            outcome=c.post('/api/genie/recover',json={}).json();self.assertEqual(outcome['status'],'NOT_COMMITTED',outcome)
            with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
                with self.assertRaises(store.Rejected):store.place(uid,digest,raw,None)
            self.assertEqual(c.get('/api/genie/state').json()['approval'],'NO_PENDING_PREVIEW')

    def test_competing_placement_and_recovery_have_one_authoritative_outcome(self):
        from backend import postgres_app_storage as store,postgres_genie_checkout as recovery
        from backend.app import ProfileIn
        with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
            token=store.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Pune',budget=1000))
            uid=store.token_profile(token)['id'];digest=sha256(token.encode()).hexdigest()
            store.add(uid,digest,'d4',1,uuid4().hex,0)
            raw=store.preview(uid,digest)['confirmation_id'];recovery.prepare(uid,digest,raw,'review-reference','session-reference')
            gate=threading.Barrier(2);out={}
            def place():
                gate.wait(timeout=5)
                try:out['place']=store.place(uid,digest,raw,None)['order_id']
                except store.Rejected:out['place']=None
            def check():
                gate.wait(timeout=5);out['recover']=recovery.reconcile(uid,digest)
            threads=[threading.Thread(target=place),threading.Thread(target=check)]
            for thread in threads:thread.start()
            for thread in threads:thread.join(10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertIn(out['recover']['status'],('OK','NOT_COMMITTED'))
            self.assertEqual(bool(out['place']),out['recover']['status']=='OK')
            if out['place']:self.assertEqual(out['recover']['order_id'],out['place'])

    def test_restart_recovers_committed_order_without_replay(self):
        from backend import postgres_app_storage as store,postgres_genie_checkout as recovery
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as c:
            credentials,state=self.account(c);self.add(c,state)
            with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
                uid,token,_=store.login(type('Login',(),credentials)());digest=sha256(token.encode()).hexdigest()
                confirmation=store.preview(uid,digest)['confirmation_id']
                recovery.prepare(uid,digest,confirmation,'synthetic-review-identity','synthetic-session-identity')
                committed=store.place(uid,digest,confirmation,None)['order_id']
            self.stop();self.start();self.assertEqual(c.post('/api/genie/login',json=credentials).status_code,200)
            self.assertEqual(c.get('/api/genie/state').json()['approval'],'PLACEMENT_UNKNOWN')
            outcome=c.post('/api/genie/recover',json={}).json()
            self.assertEqual(outcome['status'],'OK',outcome)
            self.assertTrue(outcome['read_only']);self.assertEqual(outcome['order']['order_id'],committed)
            self.assertEqual(c.post('/api/genie/recover',json={}).json()['order']['order_id'],committed)

if __name__=='__main__':unittest.main()
