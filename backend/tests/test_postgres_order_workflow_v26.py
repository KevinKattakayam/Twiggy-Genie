"""Disposable PostgreSQL tests for request-bound order workflow authority."""
import os,unittest
from uuid import uuid4
from backend.tests import test_postgres_replacements_v22 as fixtures

@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class OrderWorkflowTests(unittest.TestCase):
    setUp=fixtures.PostgresReplacementTests.setUp
    tearDown=fixtures.PostgresReplacementTests.tearDown
    write=fixtures.PostgresReplacementTests.write
    cli=fixtures.PostgresReplacementTests.cli
    prepare=fixtures.PostgresReplacementTests.prepare

    @staticmethod
    def wire(cap):return {'id':cap['id'],'fence':str(cap['fence']),'secret':cap['secret']}

    def test_preview_placement_and_cancellation_fence_and_binding(self):
        from backend import postgres_cart_workflow as workflows,postgres_replacements as leases
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();sid='independent-session'
        preview_cap=self.wire(workflows.prepare_effect(uid,digest,sid,'preview',{}))
        preview=store.preview(uid,digest,workflow=preview_cap);confirmation=preview['confirmation_id']
        with self.assertRaises(store.Rejected):store.preview(uid,digest,workflow=preview_cap)
        params={'confirmation_id':confirmation,'acknowledgement':None}
        first=workflows.prepare_effect(uid,digest,sid,'placement',params)
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET lease_expires_at=0 WHERE workflow_id=$1',(first['id'],))
        second=leases.acquire(uid,digest,sid,first['id'])
        with self.assertRaises(store.Rejected):store.place(uid,digest,confirmation,None,workflow=self.wire(first))
        self.assertIsNone(store.track(uid,digest,confirmation=confirmation))
        current={'id':first['id'],'fence':str(second['fence']),'secret':second['lease']}
        with self.assertRaises(store.Rejected):store.place(uid,digest,confirmation,12345,workflow=current)
        placed=store.place(uid,digest,confirmation,None,workflow=current);order=placed['order_id']
        self.assertFalse(placed['retry']);self.assertEqual(store.track(uid,digest,order_id=order)['state'],'PLACED')
        opid=uuid4().hex;cancel=workflows.prepare_effect(uid,digest,sid,'cancellation',{'order_id':order,'operation_id':opid})
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET lease_expires_at=0 WHERE workflow_id=$1',(cancel['id'],))
        with self.assertRaises(store.Rejected):store.cancel(uid,digest,order,opid,workflow=self.wire(cancel))
        self.assertEqual(store.track(uid,digest,order_id=order)['state'],'PLACED')
        valid=leases.acquire(uid,digest,sid,cancel['id']);cap={'id':cancel['id'],'fence':str(valid['fence']),'secret':valid['lease']}
        with self.assertRaises(store.Rejected):store.cancel(uid,digest,order,uuid4().hex,workflow=cap)
        result=store.cancel(uid,digest,order,opid,workflow=cap)
        self.assertEqual(result['state'],'CANCELLED');self.assertTrue(store.cancel(uid,digest,order,opid)['operation']['replayed'])

    def test_revoked_bearer_cannot_place_with_lease(self):
        from backend import postgres_cart_workflow as workflows
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();preview=store.preview(uid,digest);confirmation=preview['confirmation_id']
        cap=self.wire(workflows.prepare_effect(uid,digest,'session','placement',{'confirmation_id':confirmation,'acknowledgement':None}))
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.tokens SET revoked=TRUE WHERE token_hash=$1',(digest,))
        with self.assertRaises(store.Rejected):store.place(uid,digest,confirmation,None,workflow=cap)
        with connection(self.dsn) as db:self.assertEqual(int(db.static('SELECT count(*) FROM twiggy_app_v1.orders')[0][0]),0)

    def test_customer_mcp_rejects_expired_placement_and_cancellation(self):
        import socket,threading,time
        from unittest.mock import patch
        import httpx,uvicorn
        from backend import app,genie,postgres_cart_workflow as workflows
        from backend.postgres_workflow_pilot import connection
        self.write();self.assertEqual(self.cli().returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        env={'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_CATALOG_SOURCE':'unfamiliar-source',
             'TWIGGY_PROVIDER':'deterministic','TWIGGY_DEV_DB':str(self.root/'must-not-exist.sqlite')}
        server=uvicorn.Server(uvicorn.Config(app.app,host='127.0.0.1',port=port,log_level='error',access_log=False,ws='none'))
        thread=threading.Thread(target=server.run,daemon=True);original=workflows.prepare_effect
        def expired(*args):
            cap=original(*args)
            if args[3] in ('placement','cancellation'):
                with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET lease_expires_at=0 WHERE workflow_id=$1',(cap['id'],))
            return cap
        with patch.dict(os.environ,env),patch.object(genie,'MCP_URL',url+'/mcp'):
            thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    if not thread.is_alive():self.fail('Application did not start')
                    time.sleep(.1)
                else:self.fail('Application did not become ready')
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) as client:
                    credentials={'username':'order'+uuid4().hex[:16],'password':'synthetic-password-12345'}
                    profile={'diet':'veg','allergens':['peanut'],'city':'Newborough','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    state=client.get('/api/genie/state').json()
                    edit=client.post('/api/genie/cart',json={'dish_id':'plate-53','quantity':1,'operation':'add','operation_id':uuid4().hex,'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']}).json()
                    self.assertEqual(edit['result']['status'],'OK',edit)
                    draft=client.post('/api/genie/preview',json={}).json();self.assertEqual(draft['status'],'OK',draft)
                    with patch.object(workflows,'prepare_effect',side_effect=expired):
                        denied=client.post('/api/genie/approve',json={'stage':'order','review_id':draft['preview']['review_id']}).json()
                    self.assertEqual(denied['status'],'REJECTED',denied)
                    with connection(self.dsn) as db:self.assertEqual(int(db.static('SELECT count(*) FROM twiggy_app_v1.orders')[0][0]),0)
                    draft=client.post('/api/genie/preview',json={}).json();self.assertEqual(draft['status'],'OK',draft)
                    placed=client.post('/api/genie/approve',json={'stage':'order','review_id':draft['preview']['review_id']}).json()
                    self.assertEqual(placed['status'],'OK',placed);order=placed['order']['order_id']
                    with patch.object(workflows,'prepare_effect',side_effect=expired):
                        denied=client.post('/api/genie/order/cancel',json={'order_id':order}).json()
                    self.assertEqual(denied['status'],'REJECTED',denied)
                    self.assertEqual(client.post('/api/genie/order/track',json={'order_id':order}).json()['data']['state'],'PLACED')
                    self.assertEqual(client.post('/api/genie/order/cancel',json={'order_id':order}).json()['data']['state'],'CANCELLED')
                    self.assertFalse((self.root/'must-not-exist.sqlite').exists())
            finally:
                server.should_exit=True;thread.join(timeout=10);self.assertFalse(thread.is_alive())
