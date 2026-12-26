"""Actual synthetic authenticated HTTP multi-restaurant checkout."""
import copy
import json
import os
from pathlib import Path
import socket
import signal
import threading
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import httpx


class MultiRestaurantHTTPTest(unittest.TestCase):
    def test_three_accounts_review_checkout_and_track(self):
        with tempfile.TemporaryDirectory() as folder:
            db=str(Path(folder)/'group.sqlite3')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}'
            gate=Path(folder)/'gate';gate.mkdir()
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'demo','UVICORN_WS':'none','PYTHONDONTWRITEBYTECODE':'1','TWIGGY_TEST_GROUP_CHECKOUT_BARRIER':str(gate)}
            def start(module):
                child=subprocess.Popen([sys.executable,'-m','uvicorn',module+':app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if child.poll() is not None:raise RuntimeError('Server exited')
                    try:
                        if httpx.get(url+'/health',timeout=.3).status_code==200:return child
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                child.kill();child.wait(timeout=5);raise RuntimeError('Server not ready')
            process=start('tools.group_checkout_commit_barrier_v7')
            try:
                with sqlite3.connect(db) as sql:
                    catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    second=copy.deepcopy(catalog[0]);second['id']='r2';second['name']='Synthetic second venue'
                    second['dishes']=[copy.deepcopy(next(d for d in second['dishes'] if d['id']=='d4'))];second['dishes'][0]['id']='d6'
                    catalog.append(second);sql.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                clients=[httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=15) for _ in range(3)]
                try:
                    for index,client in enumerate(clients):
                        credentials={'username':f'synthetic_multi_{index}','password':'synthetic-password-only'}
                        profile={'diet':'veg','allergens':['peanut'] if index==1 else [],'city':'Pune','budget':1000,'address':'Synthetic'}
                        self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    host,a,b=clients
                    group=host.post('/api/genie/groups',json={'shared_budget_paise':150000}).json();gid=group['group_id'];revision=group['revision']
                    for participant in (a,b):
                        invitation=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':revision}).json()
                        joined=participant.post('/api/genie/groups/join',json={'token':invitation['token']});self.assertEqual(joined.status_code,200)
                        revision=joined.json()['revision']
                    self.assertEqual(a.post(f'/api/genie/groups/{gid}/restaurant-policy',json={'expected_revision':revision,'allow_multiple':True}).status_code,409)
                    enabled=host.post(f'/api/genie/groups/{gid}/restaurant-policy',json={'expected_revision':revision,'allow_multiple':True})
                    self.assertEqual(enabled.status_code,200)
                    for client,dish in ((host,'d4'),(a,'d6'),(b,'d4')):
                        state=client.get(f'/api/genie/groups/{gid}').json()
                        res=client.post(f'/api/genie/groups/{gid}/selections',json={'expected_revision':state['revision'],'expected_selection_revision':state['selection_revision'],'items':[{'dish_id':dish,'quantity':1,'locked':client is a}]})
                        self.assertEqual(res.status_code,200,res.text)
                    state=host.get(f'/api/genie/groups/{gid}').json()
                    slots=[{'member_id':m['member_id'],'quantity':1,'candidates':[m['items'][0]['dish_id']]} for m in state['members']]
                    plan=host.post(f'/api/genie/groups/{gid}/allocation',json={'expected_revision':state['revision'],'slots':slots})
                    self.assertEqual(plan.status_code,200,plan.text);self.assertEqual(plan.json()['independent_verification'],'VERIFIED')
                    p=host.post(f'/api/genie/groups/{gid}/checkout',json={'expected_revision':state['revision']})
                    self.assertEqual(p.status_code,200,p.text);p=p.json();self.assertEqual(len(p['snapshot']['restaurant_partitions']),2)
                    self.assertEqual(a.post(f'/api/genie/groups/{gid}/checkout/{p["checkout_id"]}/approve',json={'stage':'order'}).status_code,409)
                    (gate/'armed').touch();responses=[]
                    def send():
                        try:responses.append(host.post(f'/api/genie/groups/{gid}/checkout/{p["checkout_id"]}/approve',json={'stage':'order'}))
                        except httpx.HTTPError:responses.append(None)
                    thread=threading.Thread(target=send,daemon=True);thread.start();deadline=time.monotonic()+15
                    while not (gate/'committed').is_file() and time.monotonic()<deadline:
                        if process.poll() is not None:raise RuntimeError('Server exited before commit barrier')
                        time.sleep(.02)
                    self.assertTrue((gate/'committed').is_file());process.kill();process.wait(timeout=10)
                    self.assertEqual(process.returncode,-signal.SIGKILL);thread.join(timeout=5);self.assertEqual(responses,[None])
                    process=start('backend.app')
                    for index,client in enumerate(clients):
                        credentials={'username':f'synthetic_multi_{index}','password':'synthetic-password-only'}
                        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    recovered=host.get(f'/api/genie/groups/{gid}/checkout/{p["checkout_id"]}').json()
                    self.assertEqual(recovered['status'],'COMMITTED');order=recovered['order_id']
                    tracked=a.get(f'/api/genie/groups/{gid}/orders/{order}');self.assertEqual(tracked.status_code,200)
                    self.assertEqual(len(tracked.json()['restaurant_orders']),2)
                    placed=host.post(f'/api/genie/groups/{gid}/checkout/{p["checkout_id"]}/approve',json={'stage':'order'})
                    self.assertTrue(placed.json()['replayed'])
                    receipt=a.get(f'/api/genie/groups/{gid}/receipts/{placed.json()["receipt_id"]}')
                    self.assertEqual(receipt.json()['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
                    cancelled=host.post('/api/genie/order/cancel',json={'order_id':order})
                    self.assertEqual(cancelled.status_code,200,cancelled.text)
                    self.assertEqual(cancelled.json()['data']['state'],'CANCELLED')
                    tracked=a.get(f'/api/genie/groups/{gid}/orders/{order}')
                    self.assertEqual({part['state'] for part in tracked.json()['restaurant_orders']},{'CANCELLED'})
                    with sqlite3.connect(db) as sql:
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                        self.assertEqual(sql.execute('SELECT count(*) FROM group_order_partitions_v1').fetchone()[0],2)
                finally:
                    for client in clients:client.close()
            finally:
                process.terminate();process.wait(timeout=10)
