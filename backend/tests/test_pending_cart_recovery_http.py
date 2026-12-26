"""Isolated real HTTP/MCP cart-loss and owner recovery; synthetic data only."""
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx


class PendingCartRecoveryHTTPTest(unittest.TestCase):
    def run_case(self,phase):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=root/'cart.sqlite3';marker=root/'loss';marker.touch()
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(db),'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                 'TWIGGY_TEST_CART_LOSS_MARKER':str(marker),'TWIGGY_TEST_CART_LOSS_PHASE':phase,'PYTHONDONTWRITEBYTECODE':'1'}
            def start(module):
                process=subprocess.Popen([sys.executable,'-m','uvicorn',module+':app','--host','127.0.0.1','--port',str(port),'--no-access-log'],
                    env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Application exited before readiness')
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait(timeout=5);raise RuntimeError('Application readiness timeout')
            process=start('tools.cart_loss_app_34')
            try:
                profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                owner_credentials={'username':'recovery_owner','password':'synthetic-password-only'}
                other_credentials={'username':'recovery_other','password':'synthetic-password-only'}
                operation='synthetic_cart_operation_0001';workflow='synthetic_workflow_id_0001'
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=15) as owner, \
                     httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=15) as other:
                    for client,credentials in ((owner,owner_credentials),(other,other_credentials)):
                        self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    version=owner.get('/api/genie/state').json()['cart']['cart_version']
                    body={'dish_id':'d4','quantity':1,'operation':'add','operation_id':operation,
                          'workflow_id':workflow,'expected_cart_version':version}
                    self.assertEqual(owner.post('/api/genie/cart',json=body).status_code,503)
                    with sqlite3.connect(db) as sql:
                        row=sql.execute('SELECT state FROM cart_dispatch_v1 WHERE operation_id=?',(operation,)).fetchone()
                        self.assertEqual(row[0],'DISPATCH_PENDING' if phase=='BEFORE' else 'COMMITTED_PENDING_ACK')
                    process.kill();process.wait(timeout=10);process=start('backend.app')
                    for client,credentials in ((owner,owner_credentials),(other,other_credentials)):
                        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    owner_pending=owner.get('/api/genie/cart/operations/pending');self.assertEqual(owner_pending.status_code,200)
                    self.assertEqual(owner_pending.json()['operations'][0]['operation_id'],operation)
                    self.assertEqual(other.get('/api/genie/cart/operations/pending').json()['operations'],[])
                    self.assertEqual(other.post('/api/genie/cart/operations/'+operation+'/reconcile',json={}).json()['status'],'UNKNOWN')
                    recovered=owner.post('/api/genie/cart/operations/'+operation+'/reconcile',json={}).json()
                    self.assertEqual(recovered['status'],'NOT_COMMITTED' if phase=='BEFORE' else 'COMMITTED')
                    self.assertEqual(owner.get('/api/genie/cart/operations/pending').json()['operations'],[])
                    retry=owner.post('/api/genie/cart',json=body)
                    if phase=='BEFORE':self.assertEqual(retry.status_code,409)
                    else:
                        self.assertEqual(retry.status_code,200)
                        self.assertTrue(retry.json()['result']['data']['operation']['replayed'])
                    state=owner.get('/api/genie/state').json()
                    self.assertEqual(sum(x['quantity'] for x in state['cart']['items']),0 if phase=='BEFORE' else 1)
                    self.assertIsNone(state['order_id'])
                    with sqlite3.connect(db) as sql:
                        count=sql.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0]
                        outbox=sql.execute('SELECT count(*) FROM cart_outbox_v1').fetchone()[0]
                        orders=sql.execute('SELECT count(*) FROM orders').fetchone()[0]
                    self.assertEqual((count,outbox,orders),(0,0,0) if phase=='BEFORE' else (1,1,0))
                    print('synthetic cart restart recovery',phase,recovered['status'],'operations',count,'outbox',outbox,'orders',orders)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=10)

    def test_pre_dispatch_interruption(self):self.run_case('BEFORE')
    def test_committed_response_loss(self):self.run_case('AFTER')
