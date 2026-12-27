"""Whole-unit shared order uses the existing authoritative group execution."""
import unittest
from hashlib import sha256
from backend import collaborative_groups as groups, group_shared_dishes as shared, group_proposals, group_checkout, group_decision_receipts, commerce
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture

class SharedWholeUnitsTest(unittest.TestCase):
    def setUp(self):fixture.GroupCheckoutTest.setUp(self)
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)
    def draft(self,qty=3):
        state=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':1} for m in state['members']]
        quote=shared.quote(self.db,1,self.gid,state['revision'],'d4',qty,shares,bearer_digest=sha256(fixture.TOKENS[1].encode()).hexdigest())
        return state,shares,quote
    def make(self):
        state,shares,quote=self.draft()
        result=shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
        return result['proposal_id'],quote
    def test_order_with_all_approvals_verified_receipt_and_replay(self):
        state,shares,quote=self.draft()
        first=shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
        replay=shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
        self.assertFalse(first['replayed']);self.assertTrue(replay['replayed']);self.assertEqual(first['proposal_id'],replay['proposal_id'])
        proposal=first['proposal_id']
        self.assertEqual(sum(x['cost_paise'] for x in quote['shares']),60000)
        with self.assertRaises(groups.GroupConflict):group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,proposal)
        for uid in (1,2,3):
            self.assertTrue(group_proposals.inspect(self.db,uid,self.gid,proposal)['approval_required'])
            group_proposals.approve(self.db,uid,fixture.TOKENS[uid],self.gid,proposal)
        applied=group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,proposal)
        self.assertEqual(applied['status'],'COMMITTED');self.assertTrue(group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,proposal)['replayed'])
        with self.assertRaises(groups.GroupConflict):shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
        evidence=group_decision_receipts.inspect(self.db,2,fixture.TOKENS[2],self.gid,applied['receipt_id'])
        self.assertEqual(evidence['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        state=groups.inspect(self.db,1,self.gid)
        preview=group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,state['revision'])
        self.assertEqual(preview['snapshot']['total_paise'],60000)
        self.assertEqual([(x['dish_id'],x['quantity']) for x in preview['snapshot']['items']],[('d4',3)])
        order=group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')
        self.assertEqual(order['status'],'COMMITTED')
        self.assertTrue(group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')['replayed'])
        self.assertEqual(group_checkout.track(self.db,3,self.gid,order['order_id'])['order_id'],order['order_id'])
        receipt=group_decision_receipts.inspect(self.db,2,fixture.TOKENS[2],self.gid,order['receipt_id'])
        self.assertEqual(receipt['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        with connect(self.db) as db:self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],1)
        cancelled=commerce.track(self.db,1,order['order_id'],cancel=True,bearer_digest=sha256(fixture.TOKENS[1].encode()).hexdigest())
        self.assertEqual(cancelled['state'],'CANCELLED')
        self.assertEqual(group_checkout.track(self.db,3,self.gid,order['order_id'])['state'],'CANCELLED')
    def test_reject_nonconserving_units_stale_quote_and_locked_change(self):
        state,shares,quote=self.draft()
        with self.assertRaises(groups.GroupConflict):shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',2,shares,quote['quote_id'],quote['bindings'])
        groups.set_budget(self.db,1,self.gid,state['revision'],90000,shared=True)
        with self.assertRaises(groups.GroupConflict):shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
        s=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,s['revision'],s['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        state,shares,quote=self.draft()
        with self.assertRaises(groups.GroupConflict):shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
    def test_nonhost_and_changed_restrictions_cannot_create(self):
        state,shares,quote=self.draft()
        with self.assertRaises(groups.GroupConflict):shared.propose_whole_units(self.db,2,fixture.TOKENS[2],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
        with connect(self.db) as db:db.execute('update users set allergens=? where id=2',('["milk"]',))
        with self.assertRaises(groups.GroupConflict):shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings'])
    def test_concurrent_submissions_return_one_proposal(self):
        import threading
        state,shares,quote=self.draft();barrier=threading.Barrier(2);results=[];errors=[]
        def submit():
            try:
                barrier.wait(timeout=5)
                results.append(shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',3,shares,quote['quote_id'],quote['bindings']))
            except Exception as error:errors.append(type(error).__name__)
        workers=[threading.Thread(target=submit) for _ in range(2)]
        for worker in workers:worker.start()
        for worker in workers:worker.join(10)
        self.assertFalse(any(worker.is_alive() for worker in workers));self.assertEqual(errors,[])
        self.assertEqual(len({r['proposal_id'] for r in results}),1)
        self.assertEqual(sorted(r['replayed'] for r in results),[False,True])
        with connect(self.db) as db:self.assertEqual(db.execute('select count(*) from group_proposals_v1').fetchone()[0],1)
    def test_receipt_exposes_only_own_item_attribution(self):
        revision=groups.inspect(self.db,1,self.gid)['revision']
        groups.set_budget(self.db,1,self.gid,revision,200000,shared=True)
        for uid,dish in ((1,'d1'),(2,'d4'),(3,'d4')):
            state=groups.inspect(self.db,uid,self.gid)
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],[{'dish_id':dish,'quantity':1,'locked':False}])
        state=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':1} for m in state['members'] if not m['mine']]
        quote=shared.quote(self.db,1,self.gid,state['revision'],'d4',2,shares,bearer_digest=sha256(fixture.TOKENS[1].encode()).hexdigest())
        proposal=shared.propose_whole_units(self.db,1,fixture.TOKENS[1],self.gid,state['revision'],'d4',2,shares,quote['quote_id'],quote['bindings'])['proposal_id']
        for uid in (2,3):group_proposals.approve(self.db,uid,fixture.TOKENS[uid],self.gid,proposal)
        group_proposals.apply(self.db,1,fixture.TOKENS[1],self.gid,proposal)
        state=groups.inspect(self.db,1,self.gid)
        preview=group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,state['revision'])
        order=group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')
        host=group_decision_receipts.inspect(self.db,1,fixture.TOKENS[1],self.gid,order['receipt_id'])
        participant=group_decision_receipts.inspect(self.db,2,fixture.TOKENS[2],self.gid,order['receipt_id'])
        self.assertEqual(host['my_items'],[{'dish_id':'d1','quantity':1,'unit_price_paise':24900,'subtotal_paise':24900}])
        self.assertEqual(participant['my_items'],[{'dish_id':'d4','quantity':2,'unit_price_paise':20000,'subtotal_paise':40000}])
        self.assertNotIn('d1',str(participant['my_items']));self.assertNotIn('d4',str(host['my_items']))
        with self.assertRaises(groups.GroupConflict):group_decision_receipts.inspect(self.db,1,fixture.TOKENS[2],self.gid,order['receipt_id'])
    def test_http_route_requires_host_and_request_guard(self):
        import asyncio,time,httpx
        from unittest.mock import patch
        from fastapi import FastAPI
        from backend import genie
        state,shares,quote=self.draft()
        body={'expected_revision':state['revision'],'dish_id':'d4','quantity':3,'shares':shares,'quote_id':quote['quote_id'],'expected_bindings':quote['bindings']}
        sessions={f's{uid}':{'uid':uid,'token':fixture.TOKENS[uid],'expires_at':time.time()+300} for uid in (1,2,3)}
        app=FastAPI();app.include_router(genie.router);url='/api/genie/groups/'+self.gid+'/shared-dish/whole-units/propose'
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',trust_env=False) as client:
                self.assertEqual((await client.post(url,json=body,headers={'X-Twiggy-Request':'1'})).status_code,401)
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.post(url,json=body,headers={'X-Twiggy-Request':'1'})).status_code,409)
                client.cookies.set('twiggy_session','s1')
                self.assertEqual((await client.post(url,json=body)).status_code,403)
                response=await client.post(url,json=body,headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.status_code,200);self.assertEqual(response.json()['status'],'PREPARED')
        with patch.object(genie,'DB',self.db),patch.object(genie,'SESSIONS',sessions):asyncio.run(exercise())

if __name__=='__main__':unittest.main()
