"""Local Genie stream identity and owner-only cancellation integration."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from evals.organizer_tasks import parse_events


class ChatCancellationHTTPTest(unittest.TestCase):
    def test_stream_identity_and_owner_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(Path(directory)/'test.sqlite3'),
                 'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','NO_PROXY':'127.0.0.1,localhost'}
            proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(timeout=1,trust_env=False) as client:
                    for _ in range(100):
                        if proc.poll() is not None:self.fail('Server exited')
                        try:
                            if client.get(base+'/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Server did not become ready')
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as owner, \
                     httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as stranger:
                    for client in (owner,stranger):
                        response=client.post('/api/genie/session',json={'city':'Pune','diet':'veg','allergens':[],'budget':500})
                        self.assertEqual(response.status_code,200)
                    response=owner.post('/api/genie/chat',json={'message':'Show me food'})
                    self.assertEqual(response.status_code,200)
                    events=parse_events(response.text);status=events['workflow_status'][0]
                    self.assertTrue(status['cancellation_available']);workflow=status['workflow_id']
                    self.assertEqual(len(events['done']),1)
                    url='/api/genie/provider-workflows/'+workflow+'/cancel'
                    self.assertEqual(stranger.post(url,json={}).status_code,404)
                    cancelled=owner.post(url,json={})
                    self.assertEqual(cancelled.status_code,200)
                    self.assertEqual(cancelled.json()['status'],'ALREADY_ENDED')
                    self.assertIsNone(owner.get('/api/genie/state').json()['order_id'])
            finally:
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

    def test_identified_cart_add_is_idempotent_through_customer_api(self):
        with tempfile.TemporaryDirectory() as directory:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(Path(directory)/'test.sqlite3'),
                 'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','NO_PROXY':'127.0.0.1,localhost'}
            proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    for _ in range(100):
                        if proc.poll() is not None:self.fail('Server exited')
                        try:
                            if client.get('/ready',timeout=1).status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Server did not become ready')
                    self.assertEqual(client.post('/api/genie/session',json={'city':'Pune','diet':'veg','allergens':[],'budget':500}).status_code,200)
                    state=client.get('/api/genie/state').json()
                    payload={'dish_id':'d4','quantity':1,'operation':'add','expected_cart_version':state['cart']['cart_version'],
                             'cart_scope':state['cart_scope'],'operation_id':'synthetic_add_operation_001','workflow_id':'synthetic_add_workflow_001'}
                    first=client.post('/api/genie/cart',json=payload);self.assertEqual(first.status_code,200)
                    self.assertEqual(first.json()['result']['status'],'OK')
                    retry=client.post('/api/genie/cart',json=payload);self.assertEqual(retry.status_code,200)
                    self.assertEqual(retry.json()['result']['status'],'OK')
                    self.assertEqual(client.get('/api/genie/state').json()['cart']['items'][0]['quantity'],1)
            finally:
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

    def test_active_stop_fences_later_mcp_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(Path(directory)/'test.sqlite3'),
                 'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','NO_PROXY':'127.0.0.1,localhost'}
            code="""import asyncio, sys, uvicorn
from backend import genie
async def delayed(message,mcp):
    await asyncio.sleep(1)
    await genie.execute_tool(mcp,'add_to_cart',{'dish_id':'d4','quantity':1})
    yield ('text',{'text':'finished'})
genie.demo_turn=delayed
uvicorn.run('backend.app:app',host='127.0.0.1',port=int(sys.argv[1]),access_log=False,log_level='warning')
"""
            proc=subprocess.Popen([sys.executable,'-c',code,str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(timeout=1,trust_env=False) as client:
                    for _ in range(100):
                        if proc.poll() is not None:self.fail('Server exited')
                        try:
                            if client.get(base+'/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Server did not become ready')
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as owner:
                    self.assertEqual(owner.post('/api/genie/session',json={'city':'Pune','diet':'veg','allergens':[],'budget':500}).status_code,200)
                    with owner.stream('POST','/api/genie/chat',json={'message':'hello'}) as response:
                        lines=response.iter_lines();self.assertEqual(next(lines),'event: workflow_status')
                        import json
                        status=json.loads(next(lines).removeprefix('data: '));self.assertTrue(status['cancellation_available'])
                        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},cookies=owner.cookies,timeout=10,trust_env=False) as stopper:
                            stopped=stopper.post('/api/genie/provider-workflows/'+status['workflow_id']+'/cancel',json={})
                            self.assertEqual(stopped.status_code,200);self.assertEqual(stopped.json()['status'],'CANCELLATION_REQUESTED')
                        remaining='\n'.join(lines)
                        self.assertIn('event: error',remaining)
                    self.assertEqual(owner.get('/api/genie/state').json()['cart']['items'],[])
            finally:
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

if __name__=='__main__':unittest.main()
