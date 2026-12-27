"""Three authenticated synthetic customers exercise fractional HTTP checkout."""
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


class FractionalCheckoutHTTPTests(unittest.TestCase):
    def test_approved_purchase_private_receipts_and_owner_cancellation(self):
        with tempfile.TemporaryDirectory() as folder:
            database=str(Path(folder)/'catalog.sqlite3')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            url=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1'}
            log=(Path(folder)/'server.log').open('w+')
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=log,stderr=log)
            clients=[]
            try:
                for _ in range(120):
                    if process.poll() is not None:self.fail('Synthetic application exited')
                    try:
                        if httpx.get(url+'/health',timeout=.3).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                else:self.fail('Synthetic application unavailable')
                clients=[httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for _ in range(3)]
                for index,client in enumerate(clients):
                    credentials={'username':f'fractional_http_{index}','password':'synthetic-password-only'}
                    profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                host,*participants=clients
                created=host.post('/api/genie/groups',json={'shared_budget_paise':150000}).json();gid=created['group_id'];rev=created['revision']
                for participant in participants:
                    invite=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':rev}).json()
                    joined=participant.post('/api/genie/groups/join',json={'token':invite['token']});self.assertEqual(joined.status_code,200);rev=joined.json()['revision']
                state=host.get(f'/api/genie/groups/{gid}').json()
                selected=host.post(f'/api/genie/groups/{gid}/selections',json={'expected_revision':state['revision'],'expected_selection_revision':state['selection_revision'],'items':[{'dish_id':'d4','quantity':1,'locked':False}]})
                self.assertEqual(selected.status_code,200,selected.text)
                state=host.get(f'/api/genie/groups/{gid}').json()
                shares=[{'member_id':member['member_id'],'weight':index+1} for index,member in enumerate(state['members'])]
                body={'expected_revision':state['revision'],'dish_id':'d4','quantity':1,'shares':shares}
                quoted=host.post(f'/api/genie/groups/{gid}/shared-dish/quote',json=body);self.assertEqual(quoted.status_code,200,quoted.text)
                quote=quoted.json();self.assertEqual(quote['status'],'VERIFIED_QUOTE')
                review=host.post(f'/api/genie/groups/{gid}/shared-dish/reviews',json={**body,'quote_id':quote['quote_id'],'expected_bindings':quote['bindings']}).json()['review_id']
                for client in clients:
                    approved=client.post(f'/api/genie/groups/{gid}/shared-dish/reviews/{review}/approve');self.assertEqual(approved.status_code,200,approved.text)
                applied=host.post(f'/api/genie/groups/{gid}/shared-dish/reviews/{review}/apply');self.assertEqual(applied.status_code,200,applied.text)
                def replace_shared(dish_id):
                    state=host.get(f'/api/genie/groups/{gid}').json()
                    previous=host.get(f'/api/genie/groups/{gid}/shared-dish/selection').json()
                    shares=[{'member_id':member['member_id'],'weight':index+2} for index,member in enumerate(state['members'])]
                    request={'expected_revision':state['revision'],'dish_id':dish_id,'quantity':1,'shares':shares}
                    response=host.post(f'/api/genie/groups/{gid}/shared-dish/quote',json=request)
                    self.assertEqual(response.status_code,200,response.text);quote=response.json()
                    self.assertEqual(quote['status'],'VERIFIED_QUOTE')
                    response=host.post(f'/api/genie/groups/{gid}/shared-dish/replacement-reviews',json={**request,'selection_id':previous['selection_id'],'quote_id':quote['quote_id'],'expected_bindings':quote['bindings']})
                    self.assertEqual(response.status_code,200,response.text);review=response.json()['review_id']
                    denied=host.post(f'/api/genie/groups/{gid}/shared-dish/reviews/{review}/replace',json={'selection_id':previous['selection_id']})
                    self.assertEqual(denied.status_code,409)
                    for client in clients:
                        approval=client.post(f'/api/genie/groups/{gid}/shared-dish/reviews/{review}/approve')
                        self.assertEqual(approval.status_code,200,approval.text)
                    denied=participants[0].post(f'/api/genie/groups/{gid}/shared-dish/reviews/{review}/replace',json={'selection_id':previous['selection_id']})
                    self.assertEqual(denied.status_code,409)
                    result=host.post(f'/api/genie/groups/{gid}/shared-dish/reviews/{review}/replace',json={'selection_id':previous['selection_id']})
                    self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['status'],'REPLACED')
                    self.assertEqual(host.get(f'/api/genie/groups/{gid}/shared-dish/selection').json()['dish_id'],dish_id)
                    return result.json()['group_revision']
                replace_shared('d1')
                revision=replace_shared('d4')
                preview=host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':revision});self.assertEqual(preview.status_code,200,preview.text)
                draft=preview.json();self.assertEqual(draft['snapshot']['items'][0]['quantity'],2)
                cid=draft['checkout_id'];result=host.post(f'/api/genie/groups/{gid}/fractional-checkout/{cid}/approve',json={'stage':'order'})
                self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['status'],'COMMITTED')
                receipts=[]
                for client in clients:
                    listed=client.get(f'/api/genie/groups/{gid}/fractional-checkouts');self.assertEqual(listed.json()['checkouts'][0]['status'],'COMMITTED')
                    receipt=client.get(f'/api/genie/groups/{gid}/fractional-checkout/{cid}');self.assertEqual(receipt.status_code,200,receipt.text);receipts.append(receipt.json())
                self.assertEqual(sum(r['my_shared_share']['cost_paise'] for r in receipts),20000)
                self.assertTrue(all(r['my_shared_share']['purchased_quantity']==1 for r in receipts))
                denied=participants[0].post(f'/api/genie/groups/{gid}/fractional-checkout/{cid}/cancel');self.assertEqual(denied.status_code,409)
                cancelled=host.post(f'/api/genie/groups/{gid}/fractional-checkout/{cid}/cancel');log.flush()
                self.assertEqual(cancelled.json()['status'],'OK',cancelled.text+'\n'+(Path(folder)/'server.log').read_text()[-6000:])
                self.assertEqual(participants[0].get(f'/api/genie/groups/{gid}/fractional-checkout/{cid}').json()['order']['state'],'CANCELLED')
                with sqlite3.connect(database) as sql:self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            finally:
                for client in clients:client.close()
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()
                log.close()

if __name__=='__main__':unittest.main()
