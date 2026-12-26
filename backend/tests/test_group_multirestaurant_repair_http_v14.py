"""Three independent customers review and apply a multi-restaurant repair."""
import copy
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


class GroupMultiRestaurantRepairHTTPTest(unittest.TestCase):
    def test_closure_repair_preserves_locks_and_requires_affected_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            db=str(Path(directory)/'group.sqlite3')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                 'UVICORN_WS':'none','PYTHONDONTWRITEBYTECODE':'1'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
                                     env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            clients=[]
            try:
                for _ in range(150):
                    if process.poll() is not None:raise RuntimeError('Synthetic server exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:raise RuntimeError('Synthetic server readiness timeout')
                with sqlite3.connect(db) as sql:
                    catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    for rid,did in (('r2','d6'),('r3','d7')):
                        restaurant=copy.deepcopy(catalog[0]);restaurant['id']=rid;restaurant['name']='Synthetic venue '+rid
                        restaurant['dishes']=[copy.deepcopy(next(d for d in restaurant['dishes'] if d['id']=='d4'))]
                        restaurant['dishes'][0]['id']=did;catalog.append(restaurant)
                    sql.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                clients=[httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for _ in range(3)]
                credentials=[]
                for index,client in enumerate(clients):
                    auth={'username':f'repair_customer_{index}','password':'synthetic-password-only'};credentials.append(auth)
                    profile={'diet':'veg','allergens':['peanut'] if index==1 else [],'city':'Pune','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**auth,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=auth).status_code,200)
                host,affected,protected=clients
                group=host.post('/api/genie/groups',json={'shared_budget_paise':150000}).json();gid=group['group_id'];revision=group['revision']
                for member in (affected,protected):
                    invite=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':revision}).json()
                    joined=member.post('/api/genie/groups/join',json={'token':invite['token']});self.assertEqual(joined.status_code,200);revision=joined.json()['revision']
                enabled=host.post(f'/api/genie/groups/{gid}/restaurant-policy',json={'expected_revision':revision,'allow_multiple':True})
                self.assertEqual(enabled.status_code,200,enabled.text)
                state=affected.get(f'/api/genie/groups/{gid}').json()
                req=affected.post(f'/api/genie/groups/{gid}/requirements',json={'expected_revision':state['revision'],
                    'expected_requirements_revision':state['own_requirements']['revision'],'requirements':{'diet':'jain','allergens':['milk']}})
                self.assertEqual(req.status_code,200,req.text)
                ids={}
                for client,dish,locked in ((host,'d4',True),(affected,'d6',False),(protected,'d7',True)):
                    state=client.get(f'/api/genie/groups/{gid}').json();ids[dish]=state['member_id']
                    result=client.post(f'/api/genie/groups/{gid}/selections',json={'expected_revision':state['revision'],
                        'expected_selection_revision':state['selection_revision'],'items':[{'dish_id':dish,'quantity':1,'locked':locked}]})
                    self.assertEqual(result.status_code,200,result.text)
                before=host.get(f'/api/genie/groups/{gid}').json()
                preview=host.post(f'/api/genie/groups/{gid}/checkout',json={'expected_revision':before['revision']})
                self.assertEqual(preview.status_code,200,preview.text);old_id=preview.json()['checkout_id']
                with sqlite3.connect(db) as sql:
                    catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    next(r for r in catalog if r['id']=='r2')['open']=False
                    next(r for r in catalog if r['id']=='r3')['dishes'][0]['price_paise']+=1000
                    sql.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                stale=host.post(f'/api/genie/groups/{gid}/checkout/{old_id}/approve',json={'stage':'order'})
                self.assertEqual(stale.status_code,409,stale.text)
                current=host.get(f'/api/genie/groups/{gid}').json()
                slots=[{'member_id':ids['d4'],'quantity':1,'candidates':['d4']},
                       {'member_id':ids['d6'],'quantity':1,'candidates':['d6','d7']},
                       {'member_id':ids['d7'],'quantity':1,'candidates':['d7']}]
                repaired=host.post(f'/api/genie/groups/{gid}/repair',json={'expected_revision':current['revision'],'slots':slots,'max_combinations':1000})
                self.assertEqual(repaired.status_code,200,repaired.text);result=repaired.json()
                self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(result['independent_verification'],'VERIFIED')
                changes={item['member_id']:item for item in result['repair_review']['changes']}
                self.assertEqual(changes[ids['d4']]['outcome'],'PRESERVED');self.assertEqual(changes[ids['d7']]['outcome'],'PRESERVED')
                self.assertEqual(changes[ids['d6']]['after']['dish_id'],'d7')
                self.assertNotIn('peanut',json.dumps(result));self.assertNotIn('milk',json.dumps(result))
                assignment=[item['dish_id'] for item in result['assignments']]
                verified=host.post(f'/api/genie/groups/{gid}/allocation/verify',json={'expected_revision':current['revision'],
                    'slots':slots,'assignment':assignment,'expected_bindings':result['bindings']})
                self.assertEqual(verified.status_code,200,verified.text);self.assertEqual(verified.json()['status'],'VERIFIED')
                proposed=host.post(f'/api/genie/groups/{gid}/proposals',json={'expected_revision':current['revision'],
                    'slots':slots,'assignment':assignment,'expected_bindings':result['bindings']})
                self.assertEqual(proposed.status_code,200,proposed.text);pid=proposed.json()['proposal_id']
                self.assertEqual(host.post(f'/api/genie/groups/{gid}/proposals/{pid}/apply',json={}).status_code,409)
                self.assertEqual(protected.post(f'/api/genie/groups/{gid}/proposals/{pid}/approve',json={}).status_code,409)
                self.assertEqual(affected.post(f'/api/genie/groups/{gid}/proposals/{pid}/approve',json={}).status_code,200)
                applied=host.post(f'/api/genie/groups/{gid}/proposals/{pid}/apply',json={})
                self.assertEqual(applied.status_code,200,applied.text);self.assertEqual(applied.json()['status'],'COMMITTED')
                self.assertTrue(host.post(f'/api/genie/groups/{gid}/proposals/{pid}/apply',json={}).json()['replayed'])
                after=host.get(f'/api/genie/groups/{gid}').json()
                check=host.post(f'/api/genie/groups/{gid}/checkout',json={'expected_revision':after['revision']})
                self.assertEqual(check.status_code,200,check.text)
                self.assertEqual(len(check.json()['snapshot']['restaurant_partitions']),2)
                self.assertEqual(affected.post(f'/api/genie/groups/{gid}/checkout/{check.json()["checkout_id"]}/approve',json={'stage':'order'}).status_code,409)
                order=host.post(f'/api/genie/groups/{gid}/checkout/{check.json()["checkout_id"]}/approve',json={'stage':'order'})
                self.assertEqual(order.status_code,200,order.text);self.assertEqual(order.json()['status'],'COMMITTED')
                receipt=affected.get(f'/api/genie/groups/{gid}/receipts/{applied.json()["receipt_id"]}')
                self.assertEqual(receipt.status_code,200,receipt.text);self.assertEqual(receipt.json()['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
                self.assertEqual(receipt.json()['change_summary'],{'participants_changed':1,'portions_preserved':2,
                    'portions_added':1,'portions_removed':1,'locked_portions_preserved':2})
                with sqlite3.connect(db) as sql:
                    self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                    self.assertEqual(sql.execute('SELECT count(*) FROM group_order_partitions_v1').fetchone()[0],2)
            finally:
                for client in clients:client.close()
                if process.poll() is None:process.terminate();process.wait(timeout=10)
