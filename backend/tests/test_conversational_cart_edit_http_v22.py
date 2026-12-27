"""Synthetic controlled provider through real local HTTP Genie and official MCP."""
from contextlib import closing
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

ROOT=Path(__file__).resolve().parents[2]


class ConversationalCartEditHTTPTest(unittest.TestCase):
    def test_reviewed_edit_over_http_and_official_mcp(self):
        with tempfile.TemporaryDirectory() as directory:
            database=str(Path(directory)/'catalog.sqlite3')
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}'
            bootstrap=Path(directory)/'controlled_provider.py'
            bootstrap.write_text('''import json,uvicorn\nfrom backend import genie\nasync def fake(http,key,model,messages,tools):\n message=messages[-1]["content"].casefold()\n if "avoid sesame" in message:\n  name="review_order_requirements"; data={"requested_diet":"veg","request_allergens":["sesame"]}\n elif "set two portions" in message:\n  name="review_cart_edit"; data={"target_dish_id":"d1","operation":"set","quantity":2}\n else:\n  name="review_cart_replacement"; data={"target_dish_id":"d1","lower_price":True}\n return ({"role":"assistant","content":None,"tool_calls":[{"id":"controlled","type":"function","function":{"name":name,"arguments":json.dumps(data)}}]}, {})\ngenie.resilient_groq_complete=fake\nuvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only','PYTHONDONTWRITEBYTECODE':'1','NO_PROXY':'127.0.0.1,localhost'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            with (Path(directory)/'server.log').open('w+') as log:
                process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=log,stderr=log)
                try:
                    for _ in range(120):
                        if process.poll() is not None:self.fail('Synthetic application exited')
                        try:
                            if httpx.get(url+'/health',timeout=.3).status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.05)
                    else:self.fail('Synthetic application unavailable')
                    with closing(httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False)) as client:
                        identity={'username':'replacement_customer','password':'test-only-password'}
                        signup=client.post('/api/genie/signup',json={**identity,'profile':{
                            'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Fixture'}})
                        self.assertEqual(signup.status_code,202,signup.text)
                        self.assertEqual(client.post('/api/genie/login',json=identity).status_code,200)
                        for dish in ('d1','d4'):
                            result=client.post('/api/genie/cart',json={'dish_id':dish})
                            self.assertEqual(result.json()['result']['status'],'OK',result.text)
                        def reviewed(message,event):
                            before=client.get('/api/genie/state').json()['cart']
                            response=client.post('/api/genie/chat',json={'message':message})
                            self.assertEqual(response.status_code,200,response.text)
                            values=[]
                            for block in response.text.split('\n\n'):
                                lines=block.splitlines()
                                if 'event: '+event in lines:
                                    values.append(json.loads(next(line[6:] for line in lines if line.startswith('data: '))))
                            self.assertEqual(len(values),1,response.text)
                            self.assertEqual(client.get('/api/genie/state').json()['cart'],before)
                            return before,values[0]['proposals']
                        def apply(proposal):
                            result=client.post('/api/genie/proposals/apply',json={'proposal_id':proposal['proposal_id']})
                            self.assertEqual(result.json()['status'],'OK',result.text)
                            return client.get('/api/genie/state').json()['cart']
                        _,requirements=reviewed('For this order please avoid sesame and require vegetarian dishes.','order_requirements_review')
                        with closing(httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False)) as outsider:
                            other=outsider.post('/api/genie/session',json={'diet':'veg','allergens':[],'city':'Pune','budget':1000})
                            self.assertEqual(other.status_code,200,other.text)
                            denied=outsider.post('/api/genie/proposals/apply',json={'proposal_id':requirements[0]['proposal_id']})
                            self.assertEqual(denied.json()['status'],'REJECTED',denied.text)
                        restricted=apply(requirements[0])
                        self.assertEqual(restricted['constraints']['request_allergens'],['sesame'])
                        self.assertEqual(restricted['constraints']['profile_allergens'],['peanut'])
                        before,edits=reviewed('Please set two portions of Paneer rice bowl.','cart_edit_review')
                        self.assertEqual(edits[0]['review']['cart_change']['after_quantity'],2)
                        after=apply(edits[0])
                        self.assertEqual({i['dish_id']:i['quantity'] for i in after['items']},{'d1':2,'d4':1})
                        self.assertEqual(after['constraints'],before['constraints'])
                        question=client.post('/api/genie/chat',json={'message':'Find a less costly replacement.'})
                        self.assertIn('Which current cart item',question.text)
                        self.assertNotIn('event: replacement_review',question.text)
                        process.terminate()
                        process.wait(timeout=10)
                        client.cookies.clear()
                        process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=log,stderr=log)
                        for _ in range(120):
                            if process.poll() is not None:self.fail('Synthetic application exited on restart')
                            try:
                                if client.get('/health',timeout=.3).status_code==200:break
                            except httpx.HTTPError:pass
                            time.sleep(.05)
                        else:self.fail('Synthetic application unavailable after restart')
                        self.assertEqual(client.post('/api/genie/login',json=identity).status_code,200)
                        before,replacements=reviewed('Paneer rice bowl','replacement_review')
                        chosen=next(p for p in replacements if p['review']['targeted_replacement']['candidate_dish_id']=='d4')
                        final=apply(chosen)
                        self.assertEqual({i['dish_id']:i['quantity'] for i in final['items']},{'d4':3})
                        self.assertEqual(final['constraints'],before['constraints'])
                finally:
                    process.terminate()
                    try:process.wait(timeout=10)
                    except subprocess.TimeoutExpired:process.kill();process.wait()


if __name__=='__main__':unittest.main()
