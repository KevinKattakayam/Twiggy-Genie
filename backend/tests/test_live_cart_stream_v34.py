"""A confirmed MCP write reaches the customer before provider continuation."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from backend import genie

ROOT=Path(__file__).resolve().parents[2]


class CartEventGuardTest(unittest.TestCase):
    def test_only_complete_confirmed_cart_is_projected_and_redacted(self):
        cart={'cart_version':3,'items':[{'dish_id':'a','name':'Meal','quantity':1}],
              'total_paise':100,'constraints':{'diet':'veg','profile_allergens':[],
              'request_allergens':[],'budget_paise':500},'profile_state':{'address':'private'}}
        projected=genie.confirmed_cart_event({'status':'OK','data':cart})
        self.assertEqual(projected['cart_version'],3)
        self.assertNotIn('profile_state',projected)
        for result in ({'status':'UNKNOWN','data':cart},{'status':'REJECTED','data':cart},
                       {'status':'OK','data':{'cart_version':3}}, {'status':'OK','data':None}):
            self.assertIsNone(genie.confirmed_cart_event(result))


class LiveCartHTTPTest(unittest.TestCase):
    def test_cart_arrives_before_provider_continues_and_uncertain_write_does_not_emit(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);database=str(root/'catalog.sqlite3');release=root/'continue';uncertain=root/'uncertain'
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',database,'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}';bootstrap=root/'provider.py'
            bootstrap.write_text('''import asyncio,json,os,uvicorn\nfrom pathlib import Path\nfrom backend import genie\nreal=genie.execute_tool\nasync def execute(mcp,name,args):\n if name=="add_to_cart" and Path(os.environ["TEST_UNCERTAIN"]).exists():raise genie.CartUpdateUnconfirmed()\n return await real(mcp,name,args)\ngenie.execute_tool=execute\nasync def fake(http,key,model,messages,tools):\n if any(m.get("role")=="tool" for m in messages):\n  for _ in range(200):\n   if Path(os.environ["TEST_RELEASE"]).exists():return ({"role":"assistant","content":"Cart updated."},{})\n   await asyncio.sleep(.05)\n  raise RuntimeError("Customer never received cart event")\n data={"dish_id":"ck-103","quantity":1}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"synthetic","type":"function","function":{"name":"add_to_cart","arguments":json.dumps(data)}}]}, {})\ngenie.resilient_groq_complete=fake\nuvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only',
                 'TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost',
                 'TEST_RELEASE':str(release),'TEST_UNCERTAIN':str(uncertain)}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            server=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=15) as customer:
                    for _ in range(100):
                        if server.poll() is not None:self.fail('Local server exited')
                        try:
                            if customer.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Local server not ready')
                    self.assertEqual(customer.post('/api/genie/session',json={'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':1000}).status_code,200)
                    events=[];name=None;mcp_trace=[]
                    # The exact "add one ..." form now opens a verified cart
                    # review. This wording exercises the verified legacy tool
                    # path and its actual pre-continuation cart event.
                    message={'message':'Could you add one Golden Lentil Millet?'}
                    with customer.stream('POST','/api/genie/chat',json=message) as response:
                        response.raise_for_status()
                        for line in response.iter_lines():
                            if line.startswith('event: '):name=line[7:];events.append(name)
                            elif line.startswith('data: ') and name=='cart':
                                cart=json.loads(line[6:]);self.assertEqual([item['dish_id'] for item in cart['items']],['ck-103'])
                                self.assertNotIn('profile_state',cart);self.assertNotIn('address',cart)
                                release.touch()
                            elif line.startswith('data: ') and name in ('mcp_started','mcp_completed'):
                                activity=json.loads(line[6:]);mcp_trace.append((name,activity))
                    self.assertIn('cart',events);self.assertIn('done',events)
                    self.assertLess(events.index('cart'),events.index('done'))
                    self.assertIn(('mcp_completed',{'tool':'add_to_cart','label':'Updating your cart','status':'OK'}),mcp_trace)
                    self.assertTrue(all(set(payload)<= {'tool','label','status'} for _,payload in mcp_trace))
                    release.unlink()
                    with customer.stream('POST','/api/genie/chat',json=message) as response:
                        response.raise_for_status()
                        name=None
                        for line in response.iter_lines():
                            if line.startswith('event: '):name=line[7:]
                            elif line.startswith('data: ') and name=='cart':
                                committed=json.loads(line[6:])
                                break
                        else:self.fail('Did not receive the confirmed cart before disconnect')
                    self.assertEqual(committed['items'][0]['quantity'],2)
                    self.assertFalse(release.exists())
                    before=customer.get('/api/genie/state').json()['cart'];uncertain.touch()
                    self.assertEqual(before['cart_version'],committed['cart_version'])
                    self.assertEqual(before['items'],committed['items'])
                    self.assertEqual(before['total_paise'],committed['total_paise'])
                    reply=customer.post('/api/genie/chat',json=message)
                    self.assertIn('could not be confirmed',reply.text)
                    # The final authoritative refresh is allowed after the
                    # error; an unconfirmed write must not emit a success cart.
                    self.assertNotIn('event: cart\n',reply.text.split('event: error\n',1)[0])
                    self.assertIn('event: cart\n',reply.text.split('event: error\n',1)[1])
                    self.assertEqual(customer.get('/api/genie/state').json()['cart'],before)
            finally:
                server.terminate()
                try:server.wait(timeout=10)
                except subprocess.TimeoutExpired:server.kill();server.wait()


if __name__=='__main__':unittest.main()
