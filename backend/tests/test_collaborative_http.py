"""Synthetic authenticated collaboration over real local HTTP and SQLite."""
import os
import json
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

class CollaborationHTTPTest(unittest.TestCase):
    def test_three_account_invites_selections_and_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            db=str(Path(folder)/'group.sqlite3');gate=Path(folder)/'gate';gate.mkdir()
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':db,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','PYTHONDONTWRITEBYTECODE':'1','TWIGGY_TEST_GROUP_CHECKOUT_BARRIER':str(gate)}
            def start(module):
                process=subprocess.Popen([sys.executable,'-m','uvicorn',module+':app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                for _ in range(120):
                    if process.poll() is not None:raise RuntimeError('Server exited')
                    try:
                        if httpx.get(base+'/health',timeout=.3).status_code==200:return process
                    except httpx.HTTPError:pass
                    time.sleep(.05)
                process.kill();process.wait(timeout=5);raise RuntimeError('Server not ready')
            process=start('tools.group_checkout_commit_barrier_v7');thread=None
            try:
                clients=[httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) for _ in range(3)]
                try:
                    profile={'diet':'veg','allergens':[],'city':'Pune','address':'Synthetic fixture','budget':1000}
                    credentials_list=[{'username':f'group_member_{i}','password':'synthetic-password-only'} for i in range(3)]
                    for client,credentials in zip(clients,credentials_list):
                        self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                        self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    host,a,b=clients
                    created=host.post('/api/genie/groups',json={'shared_budget_paise':150000})
                    self.assertEqual(created.status_code,200);gid=created.json()['group_id'];revision=created.json()['revision']
                    self.assertEqual(a.get('/api/genie/groups/'+gid).status_code,409)
                    tokens=[]
                    for client in (a,b):
                        invite=host.post('/api/genie/groups/'+gid+'/invitations',json={'expected_revision':revision})
                        self.assertEqual(invite.status_code,200);token=invite.json()['token'];tokens.append(token)
                        join=client.post('/api/genie/groups/join',json={'token':token})
                        self.assertEqual(join.status_code,200);revision=join.json()['revision']
                    self.assertEqual(b.post('/api/genie/groups/join',json={'token':tokens[0]}).status_code,409)
                    state_a=a.get('/api/genie/groups/'+gid).json()
                    requirements={'expected_revision':state_a['revision'],'expected_requirements_revision':0,'requirements':{'allergens':['peanut'],'quantity':1}}
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/requirements',json=requirements).status_code,200)
                    state_a=a.get('/api/genie/groups/'+gid).json();state_b=b.get('/api/genie/groups/'+gid).json()
                    self.assertEqual(state_a['own_requirements']['values']['allergens'],['peanut'])
                    self.assertNotIn('peanut',str(host.get('/api/genie/groups/'+gid).json()))
                    payload={'expected_revision':state_a['revision'],'expected_selection_revision':state_a['selection_revision'],'items':[{'dish_id':'d4','quantity':1,'locked':True}]}
                    first=a.post('/api/genie/groups/'+gid+'/selections',json=payload);self.assertEqual(first.status_code,200)
                    stale={'expected_revision':state_b['revision'],'expected_selection_revision':state_b['selection_revision'],'items':[{'dish_id':'d1','quantity':1,'locked':False}]}
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/selections',json=stale).status_code,409)
                    state_b=b.get('/api/genie/groups/'+gid).json();stale['expected_revision']=state_b['revision']
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/selections',json=stale).status_code,200)
                    view=host.get('/api/genie/groups/'+gid).json()
                    self.assertEqual(len(view['members']),3);self.assertFalse(view['checkout_available'])
                    self.assertEqual(view['checkout_authorization'],'NOT_GRANTED')
                    slots=[]
                    for member in view['members']:
                        if member['member_id']==state_b['member_id']:
                            slots.extend([{'member_id':member['member_id'],'quantity':2,'candidates':['d1']},
                                          {'member_id':member['member_id'],'quantity':1,'candidates':['d2']}])
                        else:slots.append({'member_id':member['member_id'],'quantity':1,'candidates':['d4']})
                    allocation={'expected_revision':view['revision'],'slots':slots}
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/allocation',json=allocation).status_code,409)
                    planned=host.post('/api/genie/groups/'+gid+'/allocation',json=allocation)
                    self.assertEqual(planned.status_code,200);plan=planned.json()
                    self.assertEqual(plan['status'],'FEASIBLE');self.assertEqual(plan['independent_verification'],'VERIFIED')
                    self.assertEqual(plan['authorization'],'NOT_GRANTED')
                    verification={'expected_revision':view['revision'],'slots':slots,'assignment':[x['dish_id'] for x in plan['assignments']],'expected_bindings':plan['bindings']}
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/allocation/verify',json=verification).json()['status'],'VERIFIED')
                    proposal=host.post('/api/genie/groups/'+gid+'/proposals',json=verification)
                    self.assertEqual(proposal.status_code,200);pid=proposal.json()['proposal_id']
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/proposals/'+pid+'/approve',json={}).status_code,409)
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/proposals/'+pid+'/apply',json={}).status_code,409)
                    for member in (host,b):
                        self.assertEqual(member.post('/api/genie/groups/'+gid+'/proposals/'+pid+'/approve',json={}).status_code,200)
                    applied=host.post('/api/genie/groups/'+gid+'/proposals/'+pid+'/apply',json={})
                    self.assertEqual(applied.status_code,200);self.assertEqual(applied.json()['status'],'COMMITTED')
                    proposal_receipt=applied.json()['receipt_id']
                    first_receipt=a.get('/api/genie/groups/'+gid+'/receipts/'+proposal_receipt)
                    self.assertEqual(first_receipt.status_code,200)
                    self.assertEqual(first_receipt.json()['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
                    self.assertNotIn('peanut',first_receipt.text)
                    self.assertTrue(host.post('/api/genie/groups/'+gid+'/proposals/'+pid+'/apply',json={}).json()['replayed'])
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/allocation/verify',json=verification).status_code,409)
                    with sqlite3.connect(db) as sql:
                        stored=str(sql.execute('SELECT * FROM collaborative_invites_v1').fetchall())
                        self.assertTrue(all(token not in stored for token in tokens))
                        self.assertEqual(sql.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],4)
                        self.assertEqual(sql.execute('SELECT count(*) FROM group_proposals_v1 WHERE state="COMMITTED"').fetchone()[0],1)
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                    # Synthetic catalog disruption: only the unlocked participant's dish disappears.
                    with sqlite3.connect(db) as sql:
                        catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                        for venue in catalog:
                            for dish in venue['dishes']:
                                if dish['id']=='d1':dish['available']=False
                        sql.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
                    current=host.get('/api/genie/groups/'+gid).json()
                    repair_slots=[]
                    for member in current['members']:
                        if member['member_id']==state_b['member_id']:
                            repair_slots.extend([{'member_id':member['member_id'],'quantity':2,'candidates':['d3']},
                                                 {'member_id':member['member_id'],'quantity':1,'candidates':['d2']}])
                        else:repair_slots.append({'member_id':member['member_id'],'quantity':1,'candidates':['d4']})
                    repaired=host.post('/api/genie/groups/'+gid+'/repair',json={'expected_revision':current['revision'],'slots':repair_slots})
                    self.assertEqual(repaired.status_code,200);repair=repaired.json()
                    self.assertEqual(repair['status'],'FEASIBLE');self.assertEqual(repair['independent_verification'],'VERIFIED')
                    locked=next(item for item in repair['repair_review']['changes'] if item['member_id']==state_a['member_id'])
                    self.assertEqual(locked['outcome'],'PRESERVED')
                    review={'expected_revision':current['revision'],'slots':repair_slots,'assignment':[item['dish_id'] for item in repair['assignments']],'expected_bindings':repair['bindings']}
                    repair_proposal=host.post('/api/genie/groups/'+gid+'/proposals',json=review)
                    self.assertEqual(repair_proposal.status_code,200);repair_id=repair_proposal.json()['proposal_id']
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/proposals/'+repair_id+'/apply',json={}).status_code,409)
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/proposals/'+repair_id+'/approve',json={}).status_code,200)
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/proposals/'+repair_id+'/apply',json={}).json()['status'],'COMMITTED')
                    current=host.get('/api/genie/groups/'+gid).json()
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/checkout',json={'expected_revision':current['revision']}).status_code,409)
                    stale_preview=host.post('/api/genie/groups/'+gid+'/checkout',json={'expected_revision':current['revision']})
                    self.assertEqual(stale_preview.status_code,200);stale_id=stale_preview.json()['checkout_id']
                    own=b.get('/api/genie/groups/'+gid).json()
                    changed={'expected_revision':own['revision'],'expected_requirements_revision':own['own_requirements']['revision'],'requirements':{'quantity':3}}
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/requirements',json=changed).status_code,200)
                    self.assertEqual(host.post('/api/genie/groups/'+gid+'/checkout/'+stale_id+'/approve',json={'stage':'order'}).status_code,409)
                    fresh=host.get('/api/genie/groups/'+gid).json()
                    checkout=host.post('/api/genie/groups/'+gid+'/checkout',json={'expected_revision':fresh['revision']}).json()
                    cid=checkout['checkout_id']
                    review_receipt=checkout['receipt_id']
                    review_summary=a.get('/api/genie/groups/'+gid+'/receipts/'+review_receipt)
                    self.assertEqual(review_summary.status_code,200)
                    self.assertEqual(review_summary.json()['event'],'CHECKOUT_PREPARED')
                    self.assertEqual(review_summary.json()['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
                    self.assertEqual(review_summary.json()['authorization'],'NOT_GRANTED')
                    self.assertEqual(b.post('/api/genie/groups/'+gid+'/checkout/'+cid+'/approve',json={'stage':'order'}).status_code,409)
                    (gate/'armed').touch();response=[]
                    def send_checkout():
                        try:response.append(host.post('/api/genie/groups/'+gid+'/checkout/'+cid+'/approve',json={'stage':'order'}))
                        except httpx.HTTPError:response.append(None)
                    thread=threading.Thread(target=send_checkout,daemon=True);thread.start();deadline=time.monotonic()+15
                    while not (gate/'committed').is_file() and time.monotonic()<deadline:
                        if process.poll() is not None:raise RuntimeError('Server exited before checkout barrier')
                        time.sleep(.02)
                    self.assertTrue((gate/'committed').is_file());process.kill();process.wait(timeout=10)
                    self.assertEqual(process.returncode,-signal.SIGKILL);thread.join(timeout=5);self.assertEqual(response,[None])
                    process=start('backend.app')
                    for client,credentials in zip(clients,credentials_list):self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    recovered=host.get('/api/genie/groups/'+gid+'/checkout/'+cid).json()
                    self.assertEqual(recovered['status'],'COMMITTED');order_group=recovered['order_id']
                    retry=host.post('/api/genie/groups/'+gid+'/checkout/'+cid+'/approve',json={'stage':'order'}).json()
                    self.assertTrue(retry['replayed']);checkout_receipt=retry['receipt_id']
                    receipt=b.get('/api/genie/groups/'+gid+'/receipts/'+checkout_receipt)
                    self.assertEqual(receipt.status_code,200);self.assertEqual(receipt.json()['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
                    self.assertEqual(receipt.json()['current_state'],'NOT_CHECKED');self.assertNotIn('peanut',receipt.text)
                    self.assertEqual(a.get('/api/genie/groups/'+gid+'/receipts/'+review_receipt).json()['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
                    self.assertEqual(len(a.get('/api/genie/groups/'+gid+'/receipts').json()['receipts']),5)
                    with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20) as outsider:
                        credentials={'username':'group_outsider','password':'synthetic-password-only'}
                        self.assertEqual(outsider.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                        self.assertEqual(outsider.post('/api/genie/login',json=credentials).status_code,200)
                        self.assertEqual(outsider.get('/api/genie/groups/'+gid+'/receipts/'+checkout_receipt).status_code,409)
                        self.assertEqual(outsider.get('/api/genie/groups/'+gid+'/receipts/'+review_receipt).status_code,409)
                        self.assertEqual(outsider.post('/api/genie/groups/'+gid+'/receipts/'+proposal_receipt+'/delete',json={}).status_code,409)
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/receipts/'+review_receipt+'/delete',json={}).json()['status'],'REMOVED')
                    self.assertEqual(host.get('/api/genie/groups/'+gid+'/receipts/'+review_receipt).status_code,409)
                    no_marker=a.build_request('POST','/api/genie/groups/'+gid+'/receipts/'+proposal_receipt+'/delete',json={})
                    del no_marker.headers['X-Twiggy-Request']
                    self.assertEqual(a.send(no_marker).status_code,403)
                    self.assertEqual(a.get('/api/genie/groups/'+gid+'/receipts/'+proposal_receipt).status_code,200)
                    deletion=a.post('/api/genie/groups/'+gid+'/receipts/'+proposal_receipt+'/delete',json={})
                    self.assertEqual(deletion.status_code,200);self.assertEqual(deletion.json()['status'],'REMOVED')
                    self.assertEqual(a.post('/api/genie/groups/'+gid+'/receipts/'+proposal_receipt+'/delete',json={}).json()['status'],'ALREADY_REMOVED')
                    self.assertEqual(host.get('/api/genie/groups/'+gid+'/receipts/'+proposal_receipt).status_code,409)
                    self.assertEqual(b.get('/api/genie/groups/'+gid+'/checkout/'+cid).json()['order_id'],order_group)
                    first_tracking=a.get('/api/genie/groups/'+gid+'/orders/'+order_group).json()
                    self.assertEqual(first_tracking['state'],'PLACED');self.assertEqual(first_tracking['local_event'],'pending')
                    from backend import group_outbox
                    self.assertEqual(group_outbox.run_once(db)['status'],'DONE')
                    self.assertEqual(a.get('/api/genie/groups/'+gid+'/orders/'+order_group).json()['local_event'],'recorded')
                    self.assertEqual(b.get('/api/genie/groups/'+gid+'/orders/'+order_group).json()['state'],'PLACED')
                    with sqlite3.connect(db) as sql:
                        self.assertEqual(sql.execute('SELECT count(*) FROM orders').fetchone()[0],1)
                        self.assertEqual(sql.execute('SELECT count(*) FROM group_order_outbox_v1').fetchone()[0],1)
                        self.assertEqual(sql.execute('SELECT count(*) FROM group_order_members_v1').fetchone()[0],3)
                    cart=host.get('/api/genie/state').json()['cart']
                    added=host.post('/api/genie/cart',json={'dish_id':'d4','quantity':1,'operation':'add','expected_cart_version':cart['cart_version']})
                    self.assertEqual(added.status_code,200);self.assertEqual(added.json()['result']['status'],'OK')
                    preview=host.post('/api/genie/preview',json={}).json();self.assertEqual(preview['status'],'OK')
                    placed=host.post('/api/genie/approve',json={'stage':'order','review_id':preview['preview']['review_id']}).json()
                    self.assertEqual(placed['status'],'OK');order_id=placed['order']['order_id']
                    cancelled=host.post('/api/genie/order/cancel',json={'order_id':order_id})
                    self.assertEqual(cancelled.status_code,200);self.assertEqual(cancelled.json()['data']['state'],'CANCELLED')
                    recent=host.get('/api/genie/orders/cancellations').json()['operations'];self.assertEqual(len(recent),1)
                    op=recent[0]['operation_id']
                    self.assertEqual(host.post('/api/genie/orders/cancellations/'+op+'/reconcile',json={}).json()['status'],'COMMITTED')
                    self.assertEqual(b.post('/api/genie/orders/cancellations/'+op+'/reconcile',json={}).json()['status'],'UNKNOWN')
                    self.assertEqual(b.post('/api/genie/logout',json={}).status_code,200)
                    self.assertEqual(b.get('/api/genie/groups/'+gid+'/receipts/'+checkout_receipt).status_code,401)
                finally:
                    for client in clients:client.close()
            finally:
                if process.poll() is None:process.kill();process.wait(timeout=10)
                if thread is not None and thread.is_alive():thread.join(timeout=5)
