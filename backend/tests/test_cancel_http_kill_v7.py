"""Synthetic real-server SIGKILL after cancellation commit before response."""
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import httpx

class CancelHTTPKillTest(unittest.TestCase):
    def test_committed_cancellation_recovers_after_server_kill(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=str(root/'db.sqlite3');gate=root/'gate';gate.mkdir()
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','TWIGGY_TEST_CANCEL_BARRIER':str(gate),'PYTHONDONTWRITEBYTECODE':'1'}
            def start(module):
                process=subprocess.Popen([sys.executable,'-m','uvicorn',module+':app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Server exited')
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait(timeout=5);raise RuntimeError('Server not ready')
            process=start('tools.cancel_commit_barrier_v7');thread=None
            try:
                profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                creds=[{'username':'cancel_owner','password':'synthetic-password-only'},{'username':'cancel_other','password':'synthetic-password-only'}]
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) as owner,httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) as other:
                    for client,credential in zip((owner,other),creds):
                        self.assertEqual(client.post('/api/genie/signup',json={**credential,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credential).status_code,200)
                    version=owner.get('/api/genie/state').json()['cart']['cart_version']
                    self.assertEqual(owner.post('/api/genie/cart',json={'dish_id':'d4','quantity':1,'operation':'add','expected_cart_version':version}).json()['result']['status'],'OK')
                    preview=owner.post('/api/genie/preview',json={}).json();self.assertEqual(preview['status'],'OK')
                    placed=owner.post('/api/genie/approve',json={'stage':'order','review_id':preview['preview']['review_id']}).json()
                    self.assertEqual(placed['status'],'OK');order_id=placed['order']['order_id'];(gate/'armed').touch()
                    result=[]
                    def send():
                        try:result.append(owner.post('/api/genie/order/cancel',json={'order_id':order_id}))
                        except httpx.HTTPError:result.append(None)
                    thread=threading.Thread(target=send,daemon=True);thread.start();deadline=time.monotonic()+15
                    while not (gate/'committed').is_file() and time.monotonic()<deadline:
                        if process.poll() is not None:raise RuntimeError('Server exited before barrier')
                        time.sleep(.02)
                    self.assertTrue((gate/'committed').is_file());process.kill();process.wait(timeout=10)
                    self.assertEqual(process.returncode,-signal.SIGKILL);thread.join(timeout=5);self.assertEqual(result,[None])
                    process=start('backend.app')
                    for client,credential in zip((owner,other),creds):self.assertEqual(client.post('/api/genie/login',json=credential).status_code,200)
                    recent=owner.get('/api/genie/orders/cancellations').json()['operations'];self.assertEqual(len(recent),1)
                    op=recent[0]['operation_id'];self.assertEqual(owner.post('/api/genie/orders/cancellations/'+op+'/reconcile',json={}).json()['status'],'COMMITTED')
                    self.assertEqual(other.post('/api/genie/orders/cancellations/'+op+'/reconcile',json={}).json()['status'],'UNKNOWN')
                    with sqlite3.connect(db) as sql:
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders WHERE cancelled_at IS NOT NULL').fetchone()[0],1)
                        self.assertEqual(sql.execute('SELECT count(*) FROM order_cancellation_operations_v1').fetchone()[0],1)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=10)
                if thread is not None and thread.is_alive():thread.join(timeout=5)
