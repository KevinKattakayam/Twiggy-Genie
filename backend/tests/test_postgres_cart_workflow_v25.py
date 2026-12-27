"""Transaction-time workflow fencing for Genie-dispatched PostgreSQL edits."""
import os
import unittest
from uuid import uuid4
from backend.tests import test_postgres_replacements_v22 as fixtures


@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class CartWorkflowTests(unittest.TestCase):
    setUp=fixtures.PostgresReplacementTests.setUp
    tearDown=fixtures.PostgresReplacementTests.tearDown
    write=fixtures.PostgresReplacementTests.write
    cli=fixtures.PostgresReplacementTests.cli
    prepare=fixtures.PostgresReplacementTests.prepare

    @staticmethod
    def wire(cap):
        return {'id':cap['id'],'fence':str(cap['fence']),'secret':cap['secret']}

    def test_stale_worker_is_rejected_and_new_lease_commits_once(self):
        from backend import postgres_cart_workflow as workflows,postgres_replacements as leases
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();opid=uuid4().hex
        first=workflows.prepare(uid,digest,'session-A','set','plate-53',2,opid,2)
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET lease_expires_at=0 WHERE workflow_id=$1',(first['id'],))
        second=leases.acquire(uid,digest,'session-A',first['id'])
        with self.assertRaises(store.Rejected):store.edit(uid,digest,'plate-53',2,'set',opid,2,workflow=self.wire(first))
        self.assertEqual(store.cart(uid,digest)['cart_version'],2)
        cap={'id':first['id'],'fence':str(second['fence']),'secret':second['lease']}
        result=store.edit(uid,digest,'plate-53',2,'set',opid,2,workflow=cap)
        self.assertFalse(result['operation']['replayed'])
        with self.assertRaises(store.Rejected):store.edit(uid,digest,'plate-53',2,'set',opid,2,workflow=cap)
        replay=store.edit(uid,digest,'plate-53',2,'set',opid,2)
        self.assertTrue(replay['operation']['replayed'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in store.cart(uid,digest)['items']},{'plate-53':2,'plate-88':1})
        remove_id=uuid4().hex
        remove=self.wire(workflows.prepare(uid,digest,'session-A','remove','plate-88',1,remove_id,3))
        store.edit(uid,digest,'plate-88',1,'remove',remove_id,3,workflow=remove)
        self.assertEqual({i['dish_id'] for i in store.cart(uid,digest)['items']},{'plate-53'})

    def test_request_binding_revocation_and_absent_fence(self):
        from backend import postgres_cart_workflow as workflows
        from backend.postgres_workflow_pilot import connection
        store,uid,digest=self.prepare();opid=uuid4().hex
        cap=self.wire(workflows.prepare(uid,digest,'session-A','add','plate-77',1,opid,2))
        from backend.app import ProfileIn
        from hashlib import sha256
        other=store.issue_eval(ProfileIn(diet='veg',allergens=[],city='Newborough',budget=1000))
        other_uid=store.token_profile(other)['id'];other_digest=sha256(other.encode()).hexdigest()
        with self.assertRaises(store.Rejected):store.add(other_uid,other_digest,'plate-77',1,opid,2,workflow=cap)
        with self.assertRaises(store.Rejected):store.add(uid,digest,'plate-77',2,opid,2,workflow=cap)
        self.assertEqual(store.fence_cart(uid,digest,opid)['status'],'NOT_COMMITTED')
        with self.assertRaises(store.Rejected):store.add(uid,digest,'plate-77',1,opid,2,workflow=cap)
        second=uuid4().hex;new=self.wire(workflows.prepare(uid,digest,'session-A','remove','plate-88',1,second,3))
        with connection(self.dsn) as db:db.params('UPDATE twiggy_app_v1.tokens SET revoked=TRUE WHERE token_hash=$1',(digest,))
        with self.assertRaises(store.Rejected):store.edit(uid,digest,'plate-88',1,'remove',second,3,workflow=new)

    def test_http_mcp_cart_edit_carries_and_enforces_lease(self):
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
        thread=threading.Thread(target=server.run,daemon=True);original=workflows.prepare
        def expired(*args):
            cap=original(*args)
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
                    credentials={'username':'fence'+uuid4().hex[:16],'password':'synthetic-password-12345'}
                    profile={'diet':'veg','allergens':['peanut'],'city':'Newborough','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    state=client.get('/api/genie/state').json()
                    payload={'dish_id':'plate-53','quantity':1,'operation':'add','operation_id':uuid4().hex,'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']}
                    response=client.post('/api/genie/cart',json=payload).json()
                    self.assertEqual(response['result']['status'],'OK',response)
                    with connection(self.dsn) as db:
                        self.assertEqual(db.static("SELECT state FROM twiggy_app_v1.replacement_workflow_v1 WHERE operation_kind='cart_edit'")[0][0],'APPLIED')
                    state=client.get('/api/genie/state').json()
                    payload={'dish_id':'plate-53','quantity':2,'operation':'set','operation_id':uuid4().hex,'expected_cart_version':state['cart']['cart_version'],'cart_scope':state['cart_scope']}
                    with patch.object(workflows,'prepare',side_effect=expired):
                        response=client.post('/api/genie/cart',json=payload).json()
                    self.assertEqual(response['result']['status'],'REJECTED',response)
                    self.assertEqual(response['cart']['items'][0]['quantity'],1)
                    self.assertFalse((self.root/'must-not-exist.sqlite').exists())
            finally:
                server.should_exit=True;thread.join(timeout=10);self.assertFalse(thread.is_alive())

    def test_migration_preserves_existing_review_foreign_key(self):
        from pathlib import Path
        from backend.postgres_workflow_pilot import connection,StorageUnavailable
        root=Path(__file__).resolve().parents[1]/'postgres_migrations'
        with connection(self.dsn) as db:
            for migration in sorted(root.glob('*.sql')):
                if migration.name[:3] <= '011':db.static(migration.read_text())
            uid=int(db.static("INSERT INTO twiggy_app_v1.users(diet,allergens,city,budget) VALUES('veg','[]'::jsonb,'Orchard Bay',900) RETURNING id")[0][0])
            ident=uuid4().hex
            db.params("""INSERT INTO twiggy_app_v1.reviewed_replacements_v1
              (proposal_id,user_id,session_hash,token_hash,recovery_epoch,catalog_generation,catalog_revision,cart_version,profile_hash,before_items,after_items,reviewed_snapshot,expires_at,state)
              VALUES($1,$2,'session','token',1,'catalog',1,1,'profile','{}','{}','{}',9999999999,'PREPARED')""",(ident,uid))
            db.params("""INSERT INTO twiggy_app_v1.replacement_workflow_v1
              (workflow_id,user_id,session_hash,token_hash,recovery_epoch,deadline,state) VALUES($1,$2,'session','token',1,9999999999,'ACTIVE')""",(ident,uid))
            migration=(root/'012_cart_workflow_authority.sql').read_text()
            db.static(migration);db.static(migration)
            self.assertEqual(db.params('SELECT proposal_id,operation_kind FROM twiggy_app_v1.replacement_workflow_v1 WHERE workflow_id=$1',(ident,))[0],(ident,'review'))
            with self.assertRaises(StorageUnavailable):
                db.params("""INSERT INTO twiggy_app_v1.replacement_workflow_v1
                  (workflow_id,user_id,session_hash,token_hash,recovery_epoch,deadline,state,proposal_id)
                  VALUES($1,$2,'session','token',1,9999999999,'ACTIVE',$1)""",(uuid4().hex,uid))
