"""SIGKILL application server after a durable commit and before HTTP response."""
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
from backend import commerce


class CommitBeforeHTTPResponseTest(unittest.TestCase):
    def exercise(self,kind):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=str(root/'synthetic.sqlite3');gate=root/'gate';gate.mkdir()
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo',
                 'TWIGGY_TEST_COMMIT_BARRIER':str(gate),'PYTHONDONTWRITEBYTECODE':'1'}
            def start(module):
                process=subprocess.Popen([sys.executable,'-m','uvicorn',module+':app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Server exited before readiness')
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait(timeout=5);raise RuntimeError('Server readiness timeout')
            process=start('tools.assured_commit_barrier_v5');thread=None
            try:
                profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                creds={'username':'fault_owner','password':'synthetic-password-only'}
                other_creds={'username':'fault_other','password':'synthetic-password-only'}
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) as owner, httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) as other:
                    for client,credential in ((owner,creds),(other,other_creds)):
                        self.assertEqual(client.post('/api/genie/signup',json={**credential,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credential).status_code,200)
                    uid=1
                    if kind=='proposal':
                        commerce.update_cart(db,uid,[],'',1,'restrict',None,None,None,30,False)
                        reviewed=owner.post('/api/genie/proposals',json={'kind':'clear_eta'})
                        self.assertEqual(reviewed.status_code,200)
                        proposal=reviewed.json()['proposals'][0]['proposal_id']
                        path='/api/genie/proposals/apply';body={'proposal_id':proposal}
                    else:
                        version=owner.get('/api/genie/state').json()['cart']['cart_version']
                        added=owner.post('/api/genie/cart',json={'dish_id':'d4','quantity':1,'operation':'add','expected_cart_version':version})
                        self.assertEqual(added.json()['result']['status'],'OK')
                        preview=owner.post('/api/genie/preview',json={}).json()
                        self.assertEqual(preview['status'],'OK')
                        body={'stage':'order','review_id':preview['preview']['review_id']};path='/api/genie/approve'
                    (gate/'armed').write_text(kind,encoding='ascii')
                    response=[]
                    def request():
                        try:response.append(owner.post(path,json=body))
                        except httpx.HTTPError:response.append(None)
                    thread=threading.Thread(target=request,daemon=True);thread.start()
                    deadline=time.monotonic()+15
                    while not (gate/'committed').is_file() and time.monotonic()<deadline:
                        if process.poll() is not None:raise RuntimeError('Server exited before commit barrier')
                        time.sleep(.02)
                    self.assertTrue((gate/'committed').is_file(),'Commit barrier not reached')
                    process.kill();process.wait(timeout=10);self.assertEqual(process.returncode,-signal.SIGKILL)
                    thread.join(timeout=5);self.assertFalse(thread.is_alive())
                    self.assertEqual(response,[None])
                    process=start('backend.app')
                    if kind=='proposal':
                        for client,credential in ((owner,creds),(other,other_creds)):
                            self.assertEqual(client.post('/api/genie/login',json=credential).status_code,200)
                        recovered=owner.post('/api/genie/contract/recover',json={}).json()
                        self.assertEqual(recovered['status'],'APPLIED')
                        self.assertEqual(recovered['committed_evidence']['status'],'COMMITTED')
                        foreign=other.post('/api/genie/contract/recover',json={}).json()
                        self.assertEqual(foreign['committed_evidence']['status'],'UNKNOWN')
                        with sqlite3.connect(db) as sql:
                            self.assertEqual(sql.execute('SELECT count(*) FROM proposal_operation_outcomes_v1').fetchone()[0],1)
                            self.assertEqual(sql.execute("SELECT count(*) FROM proposal_operation_outcomes_v1 WHERE workflow_id IS NOT NULL AND fencing_token>0").fetchone()[0],1)
                            self.assertEqual(sql.execute("SELECT count(*) FROM approval_workflow_fences_v1 WHERE operation_kind='proposal'").fetchone()[0],1)
                            self.assertIsNone(sql.execute('SELECT max_eta_minutes FROM cart_settings WHERE user_id=?',(uid,)).fetchone()[0])
                            self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                    else:
                        retry=owner.post('/api/genie/approve/retry',json=body).json()
                        self.assertEqual(retry['status'],'OK');self.assertTrue(retry['read_only'])
                        self.assertEqual(other.post('/api/genie/approve/retry',json=body).json()['status'],'REJECTED')
                        order_id=retry['order']['order_id']
                        self.assertEqual(owner.post('/api/genie/login',json=creds).status_code,200)
                        self.assertEqual(owner.get('/api/genie/orders').json()['orders'][0]['order_id'],order_id)
                        with sqlite3.connect(db) as sql:
                            self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                            self.assertEqual(sql.execute("SELECT count(*) FROM approval_workflow_fences_v1 WHERE operation_kind='checkout'").fetchone()[0],1)
                            self.assertEqual(sql.execute('SELECT count(*) FROM cart_items WHERE user_id=?',(uid,)).fetchone()[0],0)
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=10)
                if thread is not None and thread.is_alive():thread.join(timeout=5)

    def test_reviewed_proposal_commit_survives_application_sigkill(self):self.exercise('proposal')
    def test_order_commit_survives_application_sigkill(self):self.exercise('order')
