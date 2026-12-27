"""Atomic fractional selection, without treating approval as checkout."""
from hashlib import sha256
import unittest
from backend import collaborative_groups as groups, group_shared_dishes as shared, group_checkout
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture

class FractionalSelectionTests(unittest.TestCase):
    def setUp(self):fixture.GroupCheckoutTest.setUp(self)
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)
    def digest(self,uid):return sha256(fixture.TOKENS[uid].encode()).hexdigest()
    def review(self,weights=(1,2,4)):
        group=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':weight} for m,weight in zip(group['members'],weights)]
        quote=shared.quote(self.db,1,self.gid,group['revision'],'d4',1,shares,bearer_digest=self.digest(1))
        result=shared.propose(self.db,1,self.gid,group['revision'],'d4',1,shares,quote['quote_id'],quote['bindings'],bearer_digest=self.digest(1),now=100)
        return quote,result['review_id']
    def approve_all(self,review):
        for uid in (1,2,3):shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digest(uid),now=101)
    def test_approvals_conservation_replay_and_removal_restore_checkout(self):
        quote,review=self.review()
        self.assertEqual(sum(s['cost_paise'] for s in quote['shares']),quote['subtotal_paise'])
        with self.assertRaises(groups.GroupConflict):shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=102)
        self.approve_all(review)
        with self.assertRaises(groups.GroupConflict):shared.apply_fractional(self.db,2,self.gid,review,bearer_digest=self.digest(2),now=102)
        applied=shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=102)
        self.assertEqual(applied['status'],'APPLIED');self.assertTrue(applied['checkout_supported']);self.assertEqual(applied['checkout_authorization'],'NOT_GRANTED')
        self.assertTrue(shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=103)['replayed'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('select count(*) from group_fractional_selections_v1').fetchone()[0],1)
            self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],0)
        states=[shared.inspect_fractional(self.db,u,self.gid,bearer_digest=self.digest(u)) for u in (1,2,3)]
        self.assertTrue(all(s['status']=='ACTIVE' for s in states))
        self.assertEqual(sum(s['my_share']['cost_paise'] for s in states),quote['subtotal_paise'])
        with self.assertRaises(groups.GroupConflict):group_checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,applied['group_revision'])
        with self.assertRaises(groups.GroupConflict):shared.remove_fractional(self.db,2,self.gid,applied['group_revision'],applied['selection_id'],bearer_digest=self.digest(2))
        self.assertEqual(shared.remove_fractional(self.db,1,self.gid,applied['group_revision'],applied['selection_id'],bearer_digest=self.digest(1))['status'],'REMOVED')
        self.assertEqual(shared.inspect_fractional(self.db,1,self.gid,bearer_digest=self.digest(1))['status'],'NONE')
        fixture.GroupCheckoutTest.selections(self)
        self.assertEqual(fixture.GroupCheckoutTest.preview(self)['status'],'REVIEW')
    def test_stale_and_revoked_approvals_cannot_apply(self):
        _,review=self.review();self.approve_all(review)
        shared.revoke_approval(self.db,2,self.gid,review,bearer_digest=self.digest(2))
        with self.assertRaises(groups.GroupConflict):shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=102)
        shared.approve_review(self.db,2,self.gid,review,bearer_digest=self.digest(2),now=103)
        revision=groups.inspect(self.db,1,self.gid)['revision']
        groups.set_budget(self.db,1,self.gid,revision,120000,shared=True,bearer_digest=self.digest(1))
        with self.assertRaises(groups.GroupConflict):shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=104)
    def test_revocation_after_apply_invalidates_selection_and_replay(self):
        _,review=self.review();self.approve_all(review)
        applied=shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=102)
        shared.revoke_approval(self.db,2,self.gid,review,bearer_digest=self.digest(2))
        self.assertEqual(shared.inspect_fractional(self.db,1,self.gid,bearer_digest=self.digest(1))['status'],'STALE')
        self.assertEqual(shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=103)['status'],'STALE')
        self.assertEqual(shared.remove_fractional(self.db,1,self.gid,applied['group_revision'],applied['selection_id'],bearer_digest=self.digest(1))['status'],'REMOVED')
    def test_simultaneous_apply_is_idempotent(self):
        import threading
        _,review=self.review();self.approve_all(review);gate=threading.Barrier(2);results=[];errors=[]
        def apply():
            try:gate.wait(timeout=5);results.append(shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=102))
            except Exception as error:errors.append(type(error).__name__)
        workers=[threading.Thread(target=apply) for _ in range(2)]
        for worker in workers:worker.start()
        for worker in workers:worker.join(5)
        self.assertFalse(any(worker.is_alive() for worker in workers));self.assertEqual(errors,[])
        self.assertEqual(len({r['selection_id'] for r in results}),1)
        self.assertEqual(sorted(r['replayed'] for r in results),[False,True])

    def test_http_apply_and_customer_recovery_controls(self):
        import asyncio,time,httpx
        from unittest.mock import patch
        from fastapi import FastAPI
        from backend import genie
        _,review=self.review();self.approve_all(review)
        sessions={f's{uid}':{'uid':uid,'token':fixture.TOKENS[uid],'expires_at':time.time()+300} for uid in (1,2,3)}
        app=FastAPI();app.include_router(genie.router)
        prefix='/api/genie/groups/'+self.gid+'/shared-dish/'
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',trust_env=False) as client:
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.post(prefix+'reviews/'+review+'/apply',headers={'X-Twiggy-Request':'1'})).status_code,409)
                client.cookies.set('twiggy_session','s1')
                self.assertEqual((await client.post(prefix+'reviews/'+review+'/apply')).status_code,403)
                response=await client.post(prefix+'reviews/'+review+'/apply',headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.status_code,200);applied=response.json()
                self.assertEqual((await client.get(prefix+'selection')).json()['status'],'ACTIVE')
                response=await client.post(prefix+'selection/'+applied['selection_id']+'/remove',json={'expected_revision':applied['group_revision']},headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.status_code,200);self.assertEqual(response.json()['status'],'REMOVED')
        with patch.object(genie,'DB',self.db),patch.object(genie,'SESSIONS',sessions),patch('time.time',return_value=102):asyncio.run(exercise())

    def test_changed_state_stales_selection_and_can_be_removed(self):
        _,review=self.review();self.approve_all(review)
        applied=shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digest(1),now=102)
        groups.set_budget(self.db,1,self.gid,applied['group_revision'],120000,shared=True,bearer_digest=self.digest(1))
        self.assertEqual(shared.inspect_fractional(self.db,2,self.gid,bearer_digest=self.digest(2))['status'],'STALE')
        current=groups.inspect(self.db,1,self.gid)['revision']
        self.assertEqual(shared.remove_fractional(self.db,1,self.gid,current,applied['selection_id'],bearer_digest=self.digest(1))['status'],'REMOVED')

if __name__=='__main__':unittest.main()
