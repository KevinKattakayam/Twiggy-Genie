"""Real local HTTP: five authenticated participants review and order."""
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


class LargeGroupHTTPTest(unittest.TestCase):
    def test_five_accounts_review_apply_and_checkout(self):
        with tempfile.TemporaryDirectory() as folder:
            db=str(Path(folder)/'synthetic.sqlite3')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            origin=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':origin+'/mcp','TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
                                     env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            clients=[]
            try:
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(origin+'/health',timeout=.3).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:raise RuntimeError('Synthetic server not ready')
                profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                for uid in range(1,6):
                    client=httpx.Client(base_url=origin,headers={'X-Twiggy-Request':'1'},timeout=15);clients.append(client)
                    account={'username':f'large_group_synthetic_{uid}','password':'synthetic-password-only'}
                    self.assertEqual(client.post('/api/genie/signup',json={**account,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=account).status_code,200)
                host=clients[0];response=host.post('/api/genie/groups',json={'shared_budget_paise':150000})
                self.assertEqual(response.status_code,200);gid=response.json()['group_id'];revision=response.json()['revision']
                for client in clients[1:]:
                    invite=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':revision})
                    self.assertEqual(invite.status_code,200)
                    joined=client.post('/api/genie/groups/join',json={'token':invite.json()['token']})
                    self.assertEqual(joined.status_code,200);revision=joined.json()['revision']
                own=clients[1].get(f'/api/genie/groups/{gid}').json()
                selected=clients[1].post(f'/api/genie/groups/{gid}/selections',json={
                    'expected_revision':own['revision'],'expected_selection_revision':own['selection_revision'],
                    'items':[{'dish_id':'d4','quantity':1,'locked':True}]})
                self.assertEqual(selected.status_code,200)
                state=host.get(f'/api/genie/groups/{gid}').json();self.assertEqual(len(state['members']),5)
                slots=[{'member_id':member['member_id'],'quantity':1,'candidates':['d4']} for member in state['members']]
                planned=host.post(f'/api/genie/groups/{gid}/allocation',json={'expected_revision':state['revision'],'slots':slots})
                self.assertEqual(planned.status_code,200);plan=planned.json()
                self.assertEqual((plan['status'],plan['independent_verification'],len(plan['assignments'])),('FEASIBLE','VERIFIED',5))
                proposal=host.post(f'/api/genie/groups/{gid}/proposals',json={'expected_revision':state['revision'],'slots':slots,
                    'assignment':[item['dish_id'] for item in plan['assignments']],'expected_bindings':plan['bindings']})
                self.assertEqual(proposal.status_code,200);pid=proposal.json()['proposal_id']
                self.assertEqual(host.post(f'/api/genie/groups/{gid}/proposals/{pid}/apply',json={}).status_code,409)
                for client in (clients[0],clients[2],clients[3],clients[4]):
                    self.assertEqual(client.post(f'/api/genie/groups/{gid}/proposals/{pid}/approve',json={}).status_code,200)
                applied=host.post(f'/api/genie/groups/{gid}/proposals/{pid}/apply',json={})
                self.assertEqual(applied.status_code,200);self.assertEqual(applied.json()['status'],'COMMITTED')
                preview=host.post(f'/api/genie/groups/{gid}/checkout',json={'expected_revision':applied.json()['result_revision']})
                self.assertEqual(preview.status_code,200);checkout=preview.json()['checkout_id']
                self.assertEqual(clients[4].post(f'/api/genie/groups/{gid}/checkout/{checkout}/approve',json={'stage':'order'}).status_code,409)
                placed=host.post(f'/api/genie/groups/{gid}/checkout/{checkout}/approve',json={'stage':'order'})
                self.assertEqual(placed.status_code,200);order=placed.json()['order_id']
                self.assertEqual(clients[4].get(f'/api/genie/groups/{gid}/orders/{order}').json()['state'],'PLACED')
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                    self.assertEqual(sql.execute('SELECT count(*) FROM group_order_members_v1').fetchone()[0],5)
            finally:
                for client in clients:client.close()
                if process.poll() is None:process.terminate()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
