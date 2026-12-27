"""Focused actual PostgreSQL Genie/MCP journey; requires disposable PG."""
import os
import unittest
from uuid import uuid4
import httpx
from evals.organizer_tasks import parse_events
from backend.tests import test_postgres_application_v12 as fixture


@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class PostgreSQLGenieV19(unittest.TestCase):
    setUp=fixture.PostgreSQLApplicationTest.setUp
    tearDown=fixture.PostgreSQLApplicationTest.tearDown
    start=fixture.PostgreSQLApplicationTest.start
    stop=fixture.PostgreSQLApplicationTest.stop

    def account(self,client):
        credentials={'username':'v'+uuid4().hex[:20],'password':'synthetic-password-12345'}
        profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Synthetic'}
        self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
        state=client.get('/api/genie/state');self.assertEqual(state.status_code,200,state.text)
        return state.json()

    def test_customer_discovery_cart_and_fenced_recovery(self):
        with httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as c, httpx.Client(base_url=self.url,headers={'X-Twiggy-Request':'1'},timeout=30) as other:
            state=self.account(c);other_state=self.account(other)
            response=c.post('/api/genie/chat',json={'message':'Show me food'})
            self.assertEqual(response.status_code,200,response.text)
            events=parse_events(response.text)
            self.assertEqual(events['done'][0]['mcp_calls'],1)
            self.assertTrue(events['recommendations'][0]['restaurants'])
            self.assertEqual(events['tool_completed'][0]['tool'],'search_restaurants')
            self.assertIn('not executed',c.post('/api/genie/chat',json={'message':'Place an order'}).text)
            scope=state['cart_scope'];version=state['cart']['cart_version'];operation=uuid4().hex
            body={'dish_id':'d4','quantity':1,'operation':'add','operation_id':operation,'workflow_id':uuid4().hex,'expected_cart_version':version,'cart_scope':scope}
            first=c.post('/api/genie/cart',json=body);self.assertEqual(first.status_code,200,first.text)
            self.assertEqual(first.json()['result']['status'],'OK')
            self.assertEqual(first.json()['cart']['items'][0]['quantity'],1)
            duplicate=c.post('/api/genie/cart',json=body).json();self.assertTrue(duplicate['result']['data']['operation']['replayed'])
            self.assertEqual(other.get('/api/genie/state').json()['cart']['items'],[])
            self.assertEqual(other.post('/api/genie/cart',json=body).status_code,409)
            # A fenced missing operation cannot arrive late with its previous revision.
            missing=uuid4().hex;before=c.get('/api/genie/state').json()['cart']['cart_version']
            reconciled=c.post('/api/genie/cart/operations/'+missing+'/reconcile')
            self.assertEqual(reconciled.status_code,200,reconciled.text);self.assertEqual(reconciled.json()['status'],'NOT_COMMITTED')
            late={**body,'operation_id':missing,'expected_cart_version':before}
            self.assertEqual(c.post('/api/genie/cart',json=late).json()['result']['status'],'REJECTED')
            own=c.post('/api/genie/cart/operations/'+operation+'/reconcile').json()
            self.assertEqual(own['status'],'COMMITTED')
            isolated=other.post('/api/genie/cart/operations/'+operation+'/reconcile').json()
            self.assertEqual(isolated['status'],'NOT_COMMITTED')
            settled=c.post('/api/genie/cart/settle',json={'cart_scope':scope})
            self.assertEqual(settled.status_code,200,settled.text);self.assertEqual(settled.json()['status'],'OK')
            self.assertEqual(len(settled.json()['cart']['items']),1)
            self.assertFalse(os.path.exists(self.db),'SQLite must not be created')

    def test_competing_write_and_reconciliation_are_serialized(self):
        import threading
        from hashlib import sha256
        from unittest.mock import patch
        from backend import postgres_app_storage as store
        from backend.app import ProfileIn
        with patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':os.environ['TWIGGY_TEST_POSTGRES_DSN'],'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1'}):
            token=store.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Pune',budget=1000))
            uid=store.token_profile(token)['id'];digest=sha256(token.encode()).hexdigest()
            operation=uuid4().hex;barrier=threading.Barrier(2);results={}
            def write():
                barrier.wait(timeout=5)
                try:store.add(uid,digest,'d4',1,operation,0);results['write']='COMMITTED'
                except store.Rejected:results['write']='REJECTED'
            def fence():
                barrier.wait(timeout=5);results['fence']=store.fence_cart(uid,digest,operation)['status']
            threads=[threading.Thread(target=write),threading.Thread(target=fence)]
            for thread in threads:thread.start()
            for thread in threads:thread.join(10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertIn((results.get('write'),results.get('fence')),[('COMMITTED','COMMITTED'),('REJECTED','NOT_COMMITTED')])
            self.assertEqual(len(store.cart(uid,digest)['items']),1 if results['write']=='COMMITTED' else 0)

if __name__=='__main__':unittest.main()
