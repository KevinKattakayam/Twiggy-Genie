"""Synthetic individual repair reaches the existing reviewed group transaction."""
import json,unittest
from contextlib import closing
from hashlib import sha256
from backend import collaborative_groups as groups,group_allocation,group_proposals
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture

class AutomaticIndividualRepairTests(unittest.TestCase):
    setUp=fixture.GroupCheckoutTest.setUp
    tearDown=fixture.GroupCheckoutTest.tearDown

    def token(self,uid):return sha256(fixture.TOKENS[uid].encode()).hexdigest()
    def select(self,uid,dish,locked=False):
        state=groups.inspect(self.db,uid,self.gid,bearer_digest=self.token(uid))
        groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':dish,'quantity':1,'locked':locked}],bearer_digest=self.token(uid))

    def test_auto_discovery_review_approval_and_application(self):
        self.select(1,'d4',True);self.select(2,'d1');self.select(3,'d4')
        with closing(connect(self.db)) as db,db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.token(1))
        result=group_allocation.automatic_repair(self.db,1,self.gid,state['revision'],bearer_digest=self.token(1))
        self.assertEqual(result['status'],'FEASIBLE',result);self.assertEqual(result['independent_verification'],'VERIFIED')
        host=next(m['member_id'] for m in state['members'] if m['mine'])
        self.assertEqual(next(a for a in result['assignments'] if a['member_id']==host)['dish_id'],'d4')
        self.assertNotIn('d1',[a['dish_id'] for a in result['assignments']])
        proposed=group_proposals.create(self.db,1,fixture.TOKENS[1],self.gid,result['group_revision'],result['slots'],[a['dish_id'] for a in result['assignments']],result['bindings'])
        ident=proposed['proposal_id']
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,ident)
        review=group_proposals.inspect(self.db,2,self.gid,ident,bearer_digest=self.token(2));self.assertTrue(review['approval_required'])
        group_proposals.approve(self.db,2,fixture.TOKENS[2],self.gid,ident)
        applied=group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,ident)
        self.assertEqual(applied['status'],'COMMITTED');self.assertEqual(applied['checkout_authorization'],'NOT_GRANTED')
        after=groups.inspect(self.db,2,self.gid,bearer_digest=self.token(2))
        self.assertEqual(next(m for m in after['members'] if m['mine'])['items'][0]['dish_id'],'d4')

    def test_existing_shared_basket_requires_new_review_after_personal_change(self):
        from backend import group_shared_basket,group_fractional_checkout
        self.select(1,'d4',True);self.select(2,'d1');self.select(3,'d4')
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.token(1));members=[m['member_id'] for m in state['members']]
        item={'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':3}]}
        review=group_shared_basket.propose(self.db,1,self.gid,state['revision'],[item],bearer_digest=self.token(1))['review_id']
        for uid in (1,2,3):group_shared_basket.approve(self.db,uid,self.gid,review,bearer_digest=self.token(uid))
        applied=group_shared_basket.apply(self.db,1,self.gid,review,bearer_digest=self.token(1))
        with closing(connect(self.db)) as db,db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        result=group_allocation.automatic_repair(self.db,1,self.gid,applied['group_revision'],bearer_digest=self.token(1))
        self.assertEqual(result['status'],'FEASIBLE',result);self.assertTrue(result['shared_basket_requires_fresh_review'])
        proposal=group_proposals.create(self.db,1,fixture.TOKENS[1],self.gid,result['group_revision'],result['slots'],[a['dish_id'] for a in result['assignments']],result['bindings'])['proposal_id']
        group_proposals.approve(self.db,2,fixture.TOKENS[2],self.gid,proposal)
        changed=group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,proposal)
        self.assertEqual(group_shared_basket.inspect_active(self.db,1,self.gid,bearer_digest=self.token(1))['status'],'STALE')
        with self.assertRaises(groups.GroupConflict):group_fractional_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,changed['result_revision'])

    def test_missing_selection_and_non_host_do_not_gain_authority(self):
        self.select(1,'d4');self.select(2,'d1')
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.token(1))
        result=group_allocation.automatic_repair(self.db,1,self.gid,state['revision'],bearer_digest=self.token(1))
        self.assertEqual(result['status'],'NEEDS_CUSTOMER_DECISION')
        with self.assertRaises(groups.GroupConflict):group_allocation.automatic_repair(self.db,2,self.gid,state['revision'],bearer_digest=self.token(2))

    def test_automatic_repair_respects_explicit_portions_and_keeps_other_locks(self):
        self.select(1,'d4',True);self.select(2,'d1');self.select(3,'d4')
        state=groups.inspect(self.db,2,self.gid,bearer_digest=self.token(2))
        changed=groups.set_requirements(self.db,2,self.gid,state['revision'],0,{'quantity':2},
                                        bearer_digest=self.token(2))
        result=group_allocation.automatic_repair(self.db,1,self.gid,changed['revision'],bearer_digest=self.token(1))
        self.assertEqual(result['status'],'FEASIBLE',result)
        assignments={a['member_id']:a for a in result['assignments']}
        self.assertEqual(assignments[state['member_id']]['quantity'],2)
        host=groups.inspect(self.db,1,self.gid,bearer_digest=self.token(1))
        self.assertEqual((assignments[host['member_id']]['dish_id'],assignments[host['member_id']]['quantity']),('d4',1))
        identity=group_proposals.create(self.db,1,fixture.TOKENS[1],self.gid,result['group_revision'],
            result['slots'],[a['dish_id'] for a in result['assignments']],result['bindings'])['proposal_id']
        with self.assertRaises(groups.GroupConflict):
            group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,identity)
        group_proposals.approve(self.db,2,fixture.TOKENS[2],self.gid,identity)
        self.assertEqual(group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,identity)['status'],'COMMITTED')

class AutomaticIndividualRepairHTTP(unittest.TestCase):
    def test_independent_accounts_review_and_apply_discovered_repair(self):
        import os,socket,sqlite3,subprocess,sys,tempfile,time
        from pathlib import Path
        import httpx
        with tempfile.TemporaryDirectory() as folder:
            database=str(Path(folder)/'synthetic.sqlite')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}';env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'demo','UVICORN_WS':'none','PYTHONDONTWRITEBYTECODE':'1'}
            proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);clients=[]
            try:
                for _ in range(120):
                    if proc.poll() is not None:self.fail('Application exited')
                    try:
                        if httpx.get(url+'/ready',timeout=.3,trust_env=False).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.1)
                else:self.fail('Application unavailable')
                clients=[httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for _ in range(3)]
                for index,client in enumerate(clients):
                    credentials={'username':f'individual_repair_{index}','password':'synthetic-password-only'}
                    profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                host,*participants=clients;group=host.post('/api/genie/groups',json={'shared_budget_paise':150000}).json();gid=group['group_id'];revision=group['revision']
                for participant in participants:
                    invite=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':revision}).json()
                    joined=participant.post('/api/genie/groups/join',json={'token':invite['token']});self.assertEqual(joined.status_code,200);revision=joined.json()['revision']
                for client,dish,locked in zip(clients,('d4','d1','d4'),(True,False,False)):
                    state=client.get(f'/api/genie/groups/{gid}').json()
                    selected=client.post(f'/api/genie/groups/{gid}/selections',json={'expected_revision':state['revision'],'expected_selection_revision':state['selection_revision'],'items':[{'dish_id':dish,'quantity':1,'locked':locked}]})
                    self.assertEqual(selected.status_code,200,selected.text)
                with sqlite3.connect(database) as db:
                    catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);next(d for r in catalog for d in r['dishes'] if d['id']=='d1')['available']=False
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                state=host.get(f'/api/genie/groups/{gid}').json()
                response=host.post(f'/api/genie/groups/{gid}/repair/automatic',json={'expected_revision':state['revision']})
                self.assertEqual(response.status_code,200,response.text);result=response.json();self.assertEqual(result['status'],'FEASIBLE',result)
                proposed=host.post(f'/api/genie/groups/{gid}/proposals',json={'expected_revision':result['group_revision'],'slots':result['slots'],'assignment':[a['dish_id'] for a in result['assignments']],'expected_bindings':result['bindings']})
                self.assertEqual(proposed.status_code,200,proposed.text);ident=proposed.json()['proposal_id']
                self.assertEqual(host.post(f'/api/genie/groups/{gid}/proposals/{ident}/apply').status_code,409)
                for client in clients:
                    view=client.get(f'/api/genie/groups/{gid}/proposals/{ident}').json()
                    if view['approval_required']:self.assertEqual(client.post(f'/api/genie/groups/{gid}/proposals/{ident}/approve').status_code,200)
                applied=host.post(f'/api/genie/groups/{gid}/proposals/{ident}/apply');self.assertEqual(applied.status_code,200,applied.text)
                after=participants[0].get(f'/api/genie/groups/{gid}').json();mine=next(m for m in after['members'] if m['mine'])
                self.assertNotEqual(mine['items'][0]['dish_id'],'d1')
                host_view=host.get(f'/api/genie/groups/{gid}').json();self.assertTrue(next(m for m in host_view['members'] if m['mine'])['items'][0]['locked'])
                with sqlite3.connect(database) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            finally:
                for client in clients:client.close()
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
