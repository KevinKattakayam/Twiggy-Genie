"""Synthetic authenticated collaboration over real local HTTP and SQLite."""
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

class CollaborationHTTPTest(unittest.TestCase):
    def test_three_account_invites_selections_and_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            db=str(Path(folder)/'group.sqlite3')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Server exited')
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:raise RuntimeError('Server not ready')
                clients=[httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) for _ in range(3)]
                try:
                    profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                    for i,client in enumerate(clients):
                        credentials={'username':f'group_member_{i}','password':'synthetic-password-only'}
                        self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    host,a,b=clients
                    created=host.post('/api/genie/groups',json={'shared_budget_paise':100000})
                    self.assertEqual(created.status_code,200);gid=created.json()['group_id'];revision=created.json()['revision']
                    self.assertEqual(a.get('/api/genie/groups/'+gid).status_code,409)
                    tokens=[]
                    for client in (a,b):
                        invite=host.post('/api/genie/groups/'+gid+'/invitations',json={'expected_revision':revision})
                        self.assertEqual(invite.status_code,200);token=invite.json()['token'];tokens.append(token)
                        join=client.post('/api/genie/groups/join',json={'token':token})
                        self.assertEqual(join.status_code,200);revision=join.json()['revision']
                    self.assertEqual(b.post('/api/genie/groups/join',json={'token':tokens[0]}).status_code,409)
                    state_a=a.get('/api/genie/groups/'+gid).json()
                    requirements={'expected_revision':state_a['revision'],'expected_requirements_revision':0,'requirements':{'allergens':['peanut'],'quantity':1}}
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/requirements',json=requirements).status_code,200)
                    state_a=a.get('/api/genie/groups/'+gid).json();state_b=b.get('/api/genie/groups/'+gid).json()
                    self.assertEqual(state_a['own_requirements']['values']['allergens'],['peanut'])
                    self.assertNotIn('peanut',str(host.get('/api/genie/groups/'+gid).json()))
                    payload={'expected_revision':state_a['revision'],'expected_selection_revision':state_a['selection_revision'],'items':[{'dish_id':'d4','quantity':1,'locked':True}]}
                    first=a.post('/api/genie/groups/'+gid+'/selections',json=payload);self.assertEqual(first.status_code,200)
                    stale={'expected_revision':state_b['revision'],'expected_selection_revision':state_b['selection_revision'],'items':[{'dish_id':'d4','quantity':1,'locked':False}]}
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/selections',json=stale).status_code,409)
                    state_b=b.get('/api/genie/groups/'+gid).json();stale['expected_revision']=state_b['revision']
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/selections',json=stale).status_code,200)
                    view=host.get('/api/genie/groups/'+gid).json()
                    self.assertEqual(len(view['members']),3);self.assertFalse(view['checkout_available'])
                    self.assertEqual(view['checkout_authorization'],'NOT_GRANTED')
                    slots=[{'member_id':member['member_id'],'quantity':1,'candidates':['d4']} for member in view['members']]
                    allocation={'expected_revision':view['revision'],'slots':slots}
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/allocation',json=allocation).status_code,409)
                    planned=host.post('/api/genie/groups/'+gid+'/allocation',json=allocation)
                    self.assertEqual(planned.status_code,200);plan=planned.json()
                    self.assertEqual(plan['status'],'FEASIBLE');self.assertEqual(plan['independent_verification'],'VERIFIED')
                    self.assertEqual(plan['authorization'],'NOT_GRANTED')
                    verification={'expected_revision':view['revision'],'slots':slots,'assignment':[x['dish_id'] for x in plan['assignments']],'expected_bindings':plan['bindings']}
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/allocation/verify',json=verification).json()['status'],'VERIFIED')
                    state_b=b.get('/api/genie/groups/'+gid).json()
                    changed={'expected_revision':state_b['revision'],'budget_paise':None,'shared':False}
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/budget',json=changed).status_code,200)
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/allocation/verify',json=verification).status_code,409)
                    with sqlite3.connect(db) as sql:
                        stored=str(sql.execute('SELECT * FROM collaborative_invites_v1').fetchall())
                        self.assertTrue(all(token not in stored for token in tokens))
                        self.assertEqual(sql.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],2)
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                finally:
                    for client in clients:client.close()
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=10)
