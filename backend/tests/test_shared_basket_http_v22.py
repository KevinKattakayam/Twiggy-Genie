"""Local three-account combined basket, repair and checkout integration."""
import copy,json,os,socket,sqlite3,subprocess,sys,tempfile,time,unittest
from pathlib import Path
import httpx

class SharedBasketHTTP(unittest.TestCase):
 def test_combined_review_repair_checkout_and_owner_receipts(self):
  with tempfile.TemporaryDirectory() as folder:
   database=str(Path(folder)/'catalog.sqlite3')
   with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
   url=f'http://127.0.0.1:{port}';env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_MCP_URL':url+'/mcp','TWIGGY_PROVIDER':'demo','UVICORN_WS':'none','PYTHONDONTWRITEBYTECODE':'1'}
   proc=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);clients=[]
   try:
    for _ in range(120):
     if proc.poll() is not None:self.fail('Application exited')
     try:
      if httpx.get(url+'/ready',timeout=.3).status_code==200:break
     except httpx.HTTPError:pass
     time.sleep(.1)
    else:self.fail('Application unavailable')
    with sqlite3.connect(database) as db:
     catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);second=copy.deepcopy(catalog[0]);second['id']='unfamiliar-venue';second['name']='Unfamiliar venue'
     second['dishes']=[copy.deepcopy(next(d for d in second['dishes'] if d['id']=='d4'))];second['dishes'][0].update(id='unfamiliar-dish',name='Unfamiliar dish',price_paise=20003)
     alternative=copy.deepcopy(second['dishes'][0]);alternative.update(id='unfamiliar-replacement',name='Unfamiliar replacement',price_paise=20503);second['dishes'].append(alternative)
     catalog.append(second);db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,sort_keys=True,separators=(',',':')),))
    clients=[httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for _ in range(3)]
    for index,client in enumerate(clients):
     credentials={'username':f'basket_http_{index}','password':'synthetic-password-only'};profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Synthetic'}
     self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
     self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
    host,*participants=clients;created=host.post('/api/genie/groups',json={'shared_budget_paise':150000}).json();gid=created['group_id'];revision=created['revision']
    for participant in participants:
     invite=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':revision}).json()
     joined=participant.post('/api/genie/groups/join',json={'token':invite['token']});self.assertEqual(joined.status_code,200);revision=joined.json()['revision']
    result=host.post(f'/api/genie/groups/{gid}/restaurant-policy',json={'expected_revision':revision,'allow_multiple':True});self.assertEqual(result.status_code,200);revision=result.json()['revision']
    state=host.get(f'/api/genie/groups/{gid}').json()
    personal=host.post(f'/api/genie/groups/{gid}/selections',json={'expected_revision':revision,'expected_selection_revision':state['selection_revision'],'items':[{'dish_id':'d4','quantity':1,'locked':True}]});self.assertEqual(personal.status_code,200,personal.text)
    state=host.get(f'/api/genie/groups/{gid}').json();members=[next(m['member_id'] for m in state['members'] if m['mine'])]+[m['member_id'] for m in state['members'] if not m['mine']]
    items=[{'selection_id':None,'dish_id':'d4','quantity':1,'shares':[{'member_id':members[0],'weight':1},{'member_id':members[1],'weight':2}]},
           {'selection_id':None,'dish_id':'unfamiliar-dish','quantity':1,'shares':[{'member_id':members[1],'weight':3},{'member_id':members[2],'weight':7}]}]
    def review_and_apply(items,revision,reviewers=None):
     reviewers=clients if reviewers is None else reviewers
     response=host.post(f'/api/genie/groups/{gid}/shared-basket/reviews',json={'expected_revision':revision,'items':items});self.assertEqual(response.status_code,200,response.text);review=response.json()['review_id']
     self.assertEqual(host.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{review}/apply').status_code,409)
     for client in reviewers:
      approved=client.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{review}/approve');self.assertEqual(approved.status_code,200,approved.text)
     self.assertEqual(next(c for c in reviewers if c is not host).post(f'/api/genie/groups/{gid}/shared-basket/reviews/{review}/apply').status_code,409)
     result=host.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{review}/apply');self.assertEqual(result.status_code,200,result.text);return result.json()
    applied=review_and_apply(items,state['revision']);active=host.get(f'/api/genie/groups/{gid}/shared-basket').json();self.assertEqual(active['status'],'ACTIVE')
    by_dish={v['dish_id']:v['selection_id'] for v in active['items']}
    locked_member=items[0]['shares'][1]['member_id']
    owner=next(c for c in clients if any(m['mine'] and m['member_id']==locked_member for m in c.get(f'/api/genie/groups/{gid}').json()['members']))
    locked=owner.post(f'/api/genie/groups/{gid}/shared-basket/selections/{by_dish["d4"]}/lock',json={'expected_revision':applied['group_revision'],'locked':True})
    self.assertEqual(locked.status_code,200,locked.text);applied['group_revision']=locked.json()['group_revision']
    blocked=host.post(f'/api/genie/groups/{gid}/shared-dish/selection/{active["basket_id"]}/remove',json={'expected_revision':applied['group_revision']})
    self.assertEqual(blocked.status_code,409,blocked.text)
    with sqlite3.connect(database) as db:
     catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);next(d for r in catalog for d in r['dishes'] if d['id']=='unfamiliar-dish')['available']=False
     db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,sort_keys=True,separators=(',',':')),))
     # This participant's combined shares now exceed their budget even though
     # each individual shared dish is affordable. The locked selection must
     # stay unchanged while the other selection's cost is reviewed.
     participant_uid=db.execute('SELECT user_id FROM collaborative_members_v1 WHERE group_id=? AND member_id=?',(gid,members[1])).fetchone()[0]
     db.execute('UPDATE users SET budget=180 WHERE id=?',(participant_uid,))
    self.assertEqual(host.get(f'/api/genie/groups/{gid}/shared-basket').json()['status'],'STALE')
    generated=host.post(f'/api/genie/groups/{gid}/shared-basket/repair',json={'expected_revision':applied['group_revision']})
    self.assertEqual(generated.status_code,200,generated.text);self.assertEqual(generated.json()['status'],'PREPARED',generated.text)
    self.assertEqual(generated.json()['changed_selections'],1);repair_id=generated.json()['review_id']
    self.assertEqual(generated.json()['changed_allocations'],1)
    alternatives=generated.json()['alternatives'];self.assertGreaterEqual(len(alternatives),2)
    self.assertEqual(len({item['review_id'] for item in alternatives}),len(alternatives))
    candidate_details=[]
    for candidate in alternatives:
     views=[client.get(f'/api/genie/groups/{gid}/shared-basket/reviews/{candidate["review_id"]}').json() for client in clients]
     candidate_details.append(tuple(tuple((item['selection_id'],item['dish_id'],item['my_share']['cost_paise'] if item['my_share'] else None) for item in view['items']) for view in views))
     self.assertEqual(sum(item['my_share']['cost_paise'] for view in views for item in view['items'] if item['my_share']),views[0]['total_paise']-20000)
    self.assertEqual(len(set(candidate_details)),len(candidate_details))
    view=host.get(f'/api/genie/groups/{gid}/shared-basket/reviews/{repair_id}').json()
    self.assertTrue(any(item['selection_id']==by_dish['d4'] and item['dish_id']=='d4' for item in view['items']))
    self.assertFalse(any(item['dish_id']=='unfamiliar-dish' for item in view['items']))
    for client in clients:self.assertEqual(client.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{repair_id}/approve').status_code,200)
    repaired_result=host.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{repair_id}/apply');self.assertEqual(repaired_result.status_code,200,repaired_result.text);applied=repaired_result.json()
    with sqlite3.connect(database) as db:db.execute('UPDATE users SET budget=1000 WHERE id=?',(participant_uid,))
    remaining_ids=host.get(f'/api/genie/groups/{gid}/shared-basket/reviews').json()['review_ids']
    self.assertTrue(all(candidate['review_id'] not in remaining_ids for candidate in alternatives if candidate['review_id']!=repair_id))
    repaired=[{**item,'selection_id':by_dish[item['dish_id']],**({'dish_id':'unfamiliar-replacement'} if item['dish_id']=='unfamiliar-dish' else {})} for item in items]
    self.assertEqual(host.get(f'/api/genie/groups/{gid}/shared-basket').json()['items'][0]['selection_id'] in by_dish.values(),True)
    departing=next(c for c in participants if any(m['mine'] and m['member_id']==members[2] for m in c.get(f'/api/genie/groups/{gid}').json()['members']))
    remaining=next(c for c in participants if c is not departing)
    denied=departing.post(f'/api/genie/groups/{gid}/leave',json={'expected_revision':applied['group_revision']})
    self.assertEqual(denied.status_code,409,denied.text)
    after_departure=[repaired[0],{**repaired[1],'shares':[{'member_id':members[1],'weight':3},{'member_id':members[0],'weight':7}]}]
    reviewed=review_and_apply(after_departure,applied['group_revision'])
    obsolete=host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':reviewed['group_revision']})
    self.assertEqual(obsolete.status_code,200,obsolete.text)
    left=departing.post(f'/api/genie/groups/{gid}/leave',json={'expected_revision':reviewed['group_revision']})
    self.assertEqual(left.json()['status'],'LEFT',left.text)
    stale=host.post(f'/api/genie/groups/{gid}/fractional-checkout/{obsolete.json()["checkout_id"]}/approve',json={'stage':'order'})
    self.assertEqual(stale.status_code,409,stale.text)
    applied=review_and_apply(after_departure,left.json()['group_revision'],[host,remaining])
    preview=host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':applied['group_revision']});self.assertEqual(preview.status_code,200,preview.text);draft=preview.json()
    self.assertEqual(draft['snapshot']['total_paise'],60503);self.assertEqual(len(draft['snapshot']['restaurant_partitions']),2)
    result=host.post(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}/approve',json={'stage':'order'});self.assertEqual(result.json()['status'],'COMMITTED',result.text)
    receipts=[c.get(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}').json() for c in (host,remaining)]
    self.assertEqual(sum(r['my_subtotal_paise'] for r in receipts),60503);self.assertEqual(sum(len(r['my_shared_shares']) for r in receipts),4)
    self.assertEqual(sum(share['locked_by_me'] for receipt in receipts for share in receipt['my_shared_shares']),1)
    self.assertEqual(remaining.post(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}/cancel').status_code,409)
    cancelled=host.post(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}/cancel')
    self.assertEqual(cancelled.json()['status'],'OK',cancelled.text)
    self.assertEqual(remaining.get(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}').json()['order']['state'],'CANCELLED')
    self.assertEqual(departing.get(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}').status_code,409)
    events=f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}/events'
    stream=remaining.get(events)
    self.assertEqual(stream.status_code,200,stream.text)
    self.assertIn('event: status',stream.text)
    self.assertIn('"state": "CANCELLED"',stream.text)
    self.assertNotIn('my_subtotal_paise',stream.text)
    self.assertEqual(departing.get(events).status_code,409)
    self.assertIn(httpx.get(url+events,timeout=5,trust_env=False).status_code,(401,410))
    # Historical purchaser access remains valid even if current membership is
    # later absent; streams use the same order-evidence rules as the receipt.
    with sqlite3.connect(database) as db:
     db.execute('DELETE FROM collaborative_members_v1 WHERE group_id=? AND role=?',(gid,'PARTICIPANT'))
    self.assertEqual(remaining.get(f'/api/genie/groups/{gid}/fractional-checkout/{draft["checkout_id"]}').status_code,200)
    self.assertIn('"state": "CANCELLED"',remaining.get(events).text)
   finally:
    for c in clients:c.close()
    proc.terminate()
    try:proc.wait(timeout=10)
    except subprocess.TimeoutExpired:proc.kill();proc.wait()
if __name__=='__main__':unittest.main()
