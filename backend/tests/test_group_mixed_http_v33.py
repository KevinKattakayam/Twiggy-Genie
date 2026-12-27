"""Three authenticated customers review one mixed replacement over HTTP."""
import copy,json,os,socket,sqlite3,subprocess,sys,tempfile,time,unittest
from pathlib import Path
import httpx

class MixedBasketHTTPTest(unittest.TestCase):
 def test_mixed_review_apply_and_checkout(self):
  self._journey(False)
 def test_selective_consent_preserves_only_equivalent_obligations(self):
  self._journey(False,selective=True)
 def test_automatic_mixed_repair_apply_and_checkout(self):
  self._journey(True)
 def test_reviewed_conversion_after_automatic_repair(self):
  self._journey(True,conversion=True)
 def test_final_shared_conversion_after_automatic_repair(self):
  self._journey(True,conversion='final')
 def test_individual_only_basket_can_be_repaired_after_final_conversion(self):
  self._journey(True,conversion='final',repair_individual=True)
 def test_host_initiated_removal_requires_review_then_fresh_checkout_review(self):
  self._journey(True,conversion='final',host_removal=True)
 def _journey(self,automatic,conversion=False,repair_individual=False,host_removal=False,selective=False):
  with tempfile.TemporaryDirectory() as folder:
   database=str(Path(folder)/'catalog.sqlite3')
   with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
   base=f'http://127.0.0.1:{port}';env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_MCP_URL':base+'/mcp','TWIGGY_PROVIDER':'demo','NO_PROXY':'127.0.0.1,localhost'}
   process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);clients=[]
   try:
    for _ in range(100):
     if process.poll() is not None:self.fail('Server exited')
     try:
      if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:break
     except httpx.HTTPError:pass
     time.sleep(.1)
    else:self.fail('Server unavailable')
    with sqlite3.connect(database) as db:
     catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);other=copy.deepcopy(catalog[0]);other['id']='venue-other';other['name']='Other venue';other['dishes']=[copy.deepcopy(next(d for d in other['dishes'] if d['id']=='d4'))];other['dishes'][0].update(id='shared-old',name='Shared old',price_paise=20003);catalog.append(other)
     db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
    clients=[httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for _ in range(3)]
    for index,client in enumerate(clients):
     auth={'username':f'mixed_http_{index}','password':'synthetic-password-only'};profile={'diet':'veg','allergens':['peanut'],'city':'Pune','budget':1000,'address':'Synthetic'}
     self.assertEqual(client.post('/api/genie/signup',json={**auth,'profile':profile}).status_code,202)
     self.assertEqual(client.post('/api/genie/login',json=auth).status_code,200)
    host,*others=clients;created=host.post('/api/genie/groups',json={'shared_budget_paise':150000}).json();gid=created['group_id'];revision=created['revision']
    for client in others:
     invite=host.post(f'/api/genie/groups/{gid}/invitations',json={'expected_revision':revision}).json();response=client.post('/api/genie/groups/join',json={'token':invite['token']});self.assertEqual(response.status_code,200,response.text);revision=response.json()['revision']
    response=host.post(f'/api/genie/groups/{gid}/restaurant-policy',json={'expected_revision':revision,'allow_multiple':True});self.assertEqual(response.status_code,200,response.text);revision=response.json()['revision']
    state=host.get(f'/api/genie/groups/{gid}').json();response=host.post(f'/api/genie/groups/{gid}/selections',json={'expected_revision':revision,'expected_selection_revision':state['selection_revision'],'items':[{'dish_id':'d4','quantity':1,'locked':False}]});self.assertEqual(response.status_code,200,response.text)
    state=host.get(f'/api/genie/groups/{gid}').json();members=state['members'];identities=[m['member_id'] for m in members]
    owners=[client.get(f'/api/genie/groups/{gid}').json()['member_id'] for client in others]
    shared={'selection_id':None,'dish_id':'shared-old','quantity':1,'shares':[{'member_id':member,'weight':1} for member in (owners if conversion=='final' else identities if automatic else identities[:2])]}
    initial=[shared]
    if conversion is True:
     initial.append({'selection_id':None,'dish_id':'d1','quantity':2,'shares':[{'member_id':member,'weight':1} for member in owners]})
    response=host.post(f'/api/genie/groups/{gid}/shared-basket/reviews',json={'expected_revision':state['revision'],'items':initial});self.assertEqual(response.status_code,200,response.text);rid=response.json()['review_id']
    for client in clients:self.assertEqual(client.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{rid}/approve').status_code,200)
    applied=host.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{rid}/apply');self.assertEqual(applied.status_code,200,applied.text);revision=applied.json()['group_revision']
    active=host.get(f'/api/genie/groups/{gid}/shared-basket').json();selection=active['items'][0]['selection_id']
    with sqlite3.connect(database) as db:
     catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
     for original,replacement in (('d4','personal-new'),('shared-old','shared-new')):
      for restaurant in catalog:
       target=next((d for d in restaurant['dishes'] if d['id']==original),None)
       if target:
        fresh=copy.deepcopy(target);fresh.update(id=replacement,name=replacement);target['available']=False;restaurant['dishes'].append(fresh);break
     if selective:
      venue=next(rest for rest in catalog if any(d['id']=='personal-new' for d in rest['dishes']))
      alternative=copy.deepcopy(next(d for d in venue['dishes'] if d['id']=='personal-new'))
      alternative.update(id='another-personal',name='Another personal listing')
      venue['dishes'].append(alternative)
      venue['dishes'].append({**alternative,'id':'different-allergen','allergens':['sesame']})
      shared_venue=next(rest for rest in catalog if any(d['id']=='shared-new' for d in rest['dishes']))
      shared_alternative=copy.deepcopy(next(d for d in shared_venue['dishes'] if d['id']=='shared-new'))
      shared_venue['dishes'].append({**shared_alternative,'id':'different-shared-dish','name':'Another shared listing'})
     db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
    personal=[{'member_id':m['member_id'],'items':[{'dish_id':'personal-new','quantity':1}] if m['mine'] else []} for m in members]
    url=f'/api/genie/groups/{gid}/mixed-basket/reviews'
    if automatic:
     response=host.post(f'/api/genie/groups/{gid}/mixed-basket/repair',json={'expected_revision':revision});self.assertEqual(response.status_code,200,response.text)
     proposals=response.json();self.assertEqual(proposals['status'],'PREPARED',response.text)
     self.assertGreaterEqual(len(proposals['alternatives']),2)
     review=None
     for option in proposals['alternatives']:
      candidate=host.get(url+'/'+option['review_id']).json()
      selected_personal={item['dish_id'] for item in candidate['after_personal']}
      selected_shared={item['dish_id'] for item in candidate['after_shared']}
      if ('shared-new' in selected_personal) != ('shared-new' in selected_shared):review=option['review_id'];break
     self.assertIsNotNone(review,'No multi-restaurant candidate was proposed')
    else:
     response=host.post(url,json={'expected_revision':revision,'personal':personal,'shared':[{'selection_id':selection,'dish_id':'shared-new'}]});self.assertEqual(response.status_code,200,response.text);review=response.json()['review_id']
    if selective:
     changed_personal=[{**entry,'items':[{'dish_id':'another-personal','quantity':1}]} if entry['items'] else entry for entry in personal]
     target_request={'expected_revision':revision,'personal':changed_personal,'shared':[{'selection_id':selection,'dish_id':'shared-new'}]}
     target=host.post(url,json=target_request);self.assertEqual(target.status_code,200,target.text)
     prior=review;review=target.json()['review_id']
     self.assertNotEqual(prior,review)
     self.assertEqual(host.post(url+'/'+prior+'/approve?allow_equivalent=true').status_code,200)
     self.assertEqual(others[1].post(url+'/'+prior+'/approve').status_code,200)
     self.assertTrue(host.get(url+'/'+review).json()['approval_required'])
     self.assertTrue(others[1].get(url+'/'+review).json()['approval_required'])
     changed_total=[{**entry,'items':[{'dish_id':'another-personal','quantity':2}]} if entry['items'] else entry for entry in personal]
     expensive=host.post(url,json={**target_request,'personal':changed_total})
     self.assertEqual(expensive.status_code,200,expensive.text)
     expensive_id=expensive.json()['review_id']
     changed_safety=[{**entry,'items':[{'dish_id':'different-allergen','quantity':1}]} if entry['items'] else entry for entry in personal]
     risk=host.post(url,json={**target_request,'personal':changed_safety})
     self.assertEqual(risk.status_code,200,risk.text)
     risk_id=risk.json()['review_id']
     reallocated=host.post(url,json={**target_request,'shared':[{'selection_id':selection,'dish_id':'different-shared-dish'}]})
     self.assertEqual(reallocated.status_code,200,reallocated.text)
     realloc_id=reallocated.json()['review_id']
     first=others[0]
     self.assertEqual(first.post(url+'/'+prior+'/approve?allow_equivalent=true').status_code,200)
     self.assertTrue(first.get(url+'/'+review).json()['approval_carried'])
     self.assertTrue(first.get(url+'/'+expensive_id).json()['approval_required'])
     self.assertTrue(first.get(url+'/'+risk_id).json()['approval_required'])
     self.assertTrue(first.get(url+'/'+realloc_id).json()['approval_required'])
     self.assertEqual(first.post(url+'/'+prior+'/approve').status_code,200)
     self.assertTrue(first.get(url+'/'+review).json()['approval_required'])
     self.assertEqual(first.post(url+'/'+prior+'/approve?allow_equivalent=true').status_code,200)
     self.assertEqual(first.delete(url+'/'+prior+'/approval').status_code,200)
     self.assertTrue(first.get(url+'/'+review).json()['approval_required'])
     self.assertEqual(first.post(url+'/'+prior+'/approve?allow_equivalent=true').status_code,200)
     self.assertTrue(first.get(url+'/'+review).json()['approval_carried'])
     # Revoking the target must not silently repopulate the same approval.
     other=others[1]
     self.assertEqual(other.post(url+'/'+prior+'/approve?allow_equivalent=true').status_code,200)
     self.assertTrue(other.get(url+'/'+review).json()['approval_carried'])
     self.assertEqual(other.delete(url+'/'+review+'/approval').status_code,200)
     self.assertTrue(other.get(url+'/'+review).json()['approval_required'])
    self.assertEqual(others[0].post(url+'/'+review+'/apply').status_code,409)
    self.assertIn(httpx.get(base+url+'/'+review,timeout=5,trust_env=False).status_code,(401,410))
    views=[client.get(url+'/'+review).json() for client in clients]
    self.assertEqual(sum(view['my_after_paise'] for view in views),views[0]['total_paise'])
    if selective:
     self.assertEqual(host.post(url+'/'+review+'/approve').status_code,200)
     self.assertEqual(host.post(url+'/'+review+'/apply').status_code,409)
    else:
     for client in clients[:2]:self.assertEqual(client.post(url+'/'+review+'/approve').status_code,200)
     self.assertEqual(clients[1].delete(url+'/'+review+'/approval').status_code,200)
     self.assertEqual(host.post(url+'/'+review+'/apply').status_code,409)
     self.assertEqual(clients[1].post(url+'/'+review+'/approve').status_code,200)
    self.assertEqual(clients[2].post(url+'/'+review+'/approve').status_code,200)
    result=host.post(url+'/'+review+'/apply');self.assertEqual(result.status_code,200,result.text);revision=result.json()['group_revision']
    if automatic:
     departing=others[0]
     departure_endpoint=f'/api/genie/groups/{gid}/mixed-basket/departure-repair'
     target=departing.get(f'/api/genie/groups/{gid}').json()['member_id']
     removal_endpoint=f'/api/genie/groups/{gid}/members/{target}/remove'
     if host_removal:
      self.assertEqual(host.post(removal_endpoint,json={'expected_revision':revision}).status_code,409)
      target_request={'expected_revision':revision,'target_member_id':target}
      self.assertEqual(others[1].post(departure_endpoint,json=target_request).status_code,409)
      host_id=host.get(f'/api/genie/groups/{gid}').json()['member_id']
      self.assertEqual(host.post(departure_endpoint,json={**target_request,'target_member_id':host_id}).status_code,409)
      found=host.post(departure_endpoint,json=target_request)
     else:
      found=departing.post(departure_endpoint,json={'expected_revision':revision})
     self.assertEqual(found.status_code,200,found.text);self.assertEqual(found.json()['status'],'PREPARED',found.text)
     departure=found.json()['alternatives'][0]['review_id']
     if conversion:
      review=others[1].get(url+'/'+departure).json()
      self.assertEqual(review['host_removal'],host_removal)
      self.assertEqual(review['departure_member_id'],target)
      if conversion is True:self.assertEqual([(item['dish_id'],item['quantity']) for item in review['conversions']],[('d1',2)])
      else:self.assertEqual(len(review['conversions']),1);self.assertEqual(review['conversions'][0]['quantity'],1);self.assertEqual(review['after_shared'],[])
      self.assertEqual(sum(client.get(url+'/'+departure).json()['my_after_paise'] for client in clients),review['total_paise'])
     self.assertEqual(departing.post(f'/api/genie/groups/{gid}/leave',json={'expected_revision':revision}).status_code,409)
     if host_removal:
      for client in (host,others[1]):self.assertEqual(client.post(url+'/'+departure+'/approve').status_code,200)
      self.assertEqual(host.post(url+'/'+departure+'/apply').status_code,409)
      self.assertEqual(host.post(removal_endpoint,json={'expected_revision':revision}).status_code,409)
      self.assertEqual(departing.post(url+'/'+departure+'/approve').status_code,200)
     else:
      for client in clients:self.assertEqual(client.post(url+'/'+departure+'/approve').status_code,200)
     changed=host.post(url+'/'+departure+'/apply');self.assertEqual(changed.status_code,200,changed.text);revision=changed.json()['group_revision']
     if host_removal:
      left=host.post(removal_endpoint,json={'expected_revision':revision});self.assertEqual(left.status_code,200,left.text);revision=left.json()['revision']
      self.assertEqual(host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':revision}).status_code,409)
     else:
      left=departing.post(f'/api/genie/groups/{gid}/leave',json={'expected_revision':revision});self.assertEqual(left.status_code,200,left.text);revision=left.json()['group_revision']
     self.assertNotEqual(departing.get(f'/api/genie/groups/{gid}').status_code,200)
     rereview=host.post(f'/api/genie/groups/{gid}/shared-basket/rereview',json={'expected_revision':revision});self.assertEqual(rereview.status_code,200,rereview.text)
     rid=rereview.json()['review_id']
     for client in (host,others[1]):self.assertEqual(client.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{rid}/approve').status_code,200)
     final=host.post(f'/api/genie/groups/{gid}/shared-basket/reviews/{rid}/apply');self.assertEqual(final.status_code,200,final.text);revision=final.json()['group_revision']
     if repair_individual:
      converted=review['conversions'][0]['dish_id']
      with sqlite3.connect(database) as db:
       catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
       for restaurant in catalog:
        dish=next((item for item in restaurant['dishes'] if item['id']==converted),None)
        if dish:
         replacement=copy.deepcopy(dish);replacement.update(id='unfamiliar-repair-73',name='Unfamiliar replacement');dish['available']=False
         restaurant['dishes'].append(replacement);break
       else:self.fail('Converted selection missing from fixture catalog')
       db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
      self.assertNotEqual(host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':revision}).status_code,200)
      found=host.post(f'/api/genie/groups/{gid}/mixed-basket/repair',json={'expected_revision':revision})
      self.assertEqual(found.status_code,200,found.text);self.assertEqual(found.json()['status'],'PREPARED',found.text)
      choices=found.json()['alternatives'];chosen=None
      for option in choices:
       view=others[1].get(url+'/'+option['review_id']).json()
       if any(item['dish_id']=='unfamiliar-repair-73' for item in view['after_personal']):chosen=option['review_id'];break
      self.assertIsNotNone(chosen,'No verified repair retained the participant selection')
      self.assertEqual(host.post(url+'/'+chosen+'/approve').status_code,200)
      self.assertEqual(host.post(url+'/'+chosen+'/apply').status_code,409)
      self.assertEqual(others[1].post(url+'/'+chosen+'/approve').status_code,200)
      applied=host.post(url+'/'+chosen+'/apply');self.assertEqual(applied.status_code,200,applied.text);revision=applied.json()['group_revision']
    if selective:
     with sqlite3.connect(database) as db:
      proof=db.execute('SELECT * FROM group_mixed_carried_approvals_v1 WHERE review_id=?',(review,)).fetchall()
      self.assertEqual(len(proof),1)
      db.execute('DELETE FROM group_mixed_carried_approvals_v1 WHERE review_id=?',(review,))
     self.assertEqual(host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':revision}).status_code,409)
     with sqlite3.connect(database) as db:
      db.executemany('INSERT INTO group_mixed_carried_approvals_v1 VALUES(?,?,?,?,?,?)',proof)
    draft=host.post(f'/api/genie/groups/{gid}/fractional-checkout',json={'expected_revision':revision});self.assertEqual(draft.status_code,200,draft.text)
    self.assertEqual(len(draft.json()['snapshot']['restaurant_partitions']),2)
    placed=host.post(f'/api/genie/groups/{gid}/fractional-checkout/{draft.json()["checkout_id"]}/approve',json={'stage':'order'});self.assertEqual(placed.json()['status'],'COMMITTED',placed.text)
   finally:
    for client in clients:client.close()
    process.terminate()
    try:process.wait(timeout=10)
    except subprocess.TimeoutExpired:process.kill();process.wait()
