"""Shared cost review must remain private, revision-bound and non-authorizing."""
from hashlib import sha256
import unittest
from backend import collaborative_groups as groups, group_shared_dishes as shared
from backend.dev_api import connect
from backend.tests import test_group_allocation_v6 as fixture

class SharedReviewTests(unittest.TestCase):
    def setUp(self):
        fixture.GroupAllocationTest.setUp(self)
        self.digests={}
        with connect(self.db) as db:
            for uid in (1,2,3):
                token=f'shared-review-token-{uid}';digest=sha256(token.encode()).hexdigest()
                db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(digest,uid));self.digests[uid]=digest
    def tearDown(self):fixture.GroupAllocationTest.tearDown(self)
    def setup_review(self):
        g=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':1} for m in g['members']]
        q=shared.quote(self.db,1,self.gid,g['revision'],'d4',1,shares,bearer_digest=self.digests[1])
        review=shared.propose(self.db,1,self.gid,g['revision'],'d4',1,shares,q['quote_id'],q['bindings'],bearer_digest=self.digests[1],now=100)
        return q,review['review_id']
    def test_review_all_participants_with_no_basket_effect(self):
        q,review=self.setup_review()
        for uid in (1,2,3):
            state=shared.inspect_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid],now=101)
            self.assertTrue(state['approval_required'])
            self.assertFalse(state['checkout_supported'])
            self.assertEqual(shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid],now=102)['status'],'APPROVED')
        state=shared.inspect_review(self.db,1,self.gid,review,bearer_digest=self.digests[1],now=103)
        self.assertTrue(state['all_approved'])
        self.assertEqual(sum(s['cost_paise'] for s in state['shares']),state['subtotal_paise'])
        self.assertEqual(state['checkout_authorization'],'NOT_GRANTED')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM group_shared_review_approvals_v1').fetchone()[0],3)
        self.assertEqual(shared.approve_review(self.db,2,self.gid,review,bearer_digest=self.digests[2],now=104)['status'],'APPROVED')
        self.assertTrue(shared.revoke_approval(self.db,2,self.gid,review,bearer_digest=self.digests[2])['changed'])
        self.assertFalse(shared.inspect_review(self.db,1,self.gid,review,bearer_digest=self.digests[1],now=105)['all_approved'])
    def test_wrong_actor_revoked_session_and_expiry(self):
        q,review=self.setup_review()
        with self.assertRaises(groups.GroupConflict):shared.inspect_review(self.db,999,self.gid,review,now=101)
        with self.assertRaises(groups.GroupConflict):shared.approve_review(self.db,2,self.gid,review,bearer_digest='revoked',now=101)
        with self.assertRaises(groups.GroupConflict):shared.approve_review(self.db,2,self.gid,review,bearer_digest=self.digests[2],now=700)
        with self.assertRaises(groups.GroupConflict):shared.withdraw_review(self.db,2,self.gid,review,bearer_digest=self.digests[2])
    def test_revision_price_profile_and_tamper_invalidate(self):
        q,review=self.setup_review()
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
        with self.assertRaises(groups.GroupConflict):shared.approve_review(self.db,2,self.gid,review,bearer_digest=self.digests[2],now=101)
        self.assertEqual(shared.withdraw_review(self.db,1,self.gid,review,bearer_digest=self.digests[1])['status'],'WITHDRAWN')
        with self.assertRaises(groups.GroupConflict):shared.inspect_review(self.db,1,self.gid,review,bearer_digest=self.digests[1],now=101)
    def test_group_revision_and_quote_tampering_invalidate(self):
        q,review=self.setup_review()
        revision=groups.inspect(self.db,1,self.gid)['revision']
        groups.set_budget(self.db,1,self.gid,revision,123000,shared=True,bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):shared.approve_review(self.db,2,self.gid,review,bearer_digest=self.digests[2],now=101)
        shared.withdraw_review(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        q,review=self.setup_review()
        with connect(self.db) as db:db.execute("UPDATE group_shared_reviews_v1 SET quote_json='{}' WHERE review_id=?",(review,))
        with self.assertRaises(groups.GroupConflict):shared.approve_review(self.db,2,self.gid,review,bearer_digest=self.digests[2],now=101)
    def test_host_cannot_create_from_changed_quote(self):
        g=groups.inspect(self.db,1,self.gid);shares=[{'member_id':m['member_id'],'weight':1} for m in g['members']]
        q=shared.quote(self.db,1,self.gid,g['revision'],'d4',1,shares,bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):shared.propose(self.db,1,self.gid,g['revision'],'d4',2,shares,q['quote_id'],q['bindings'],bearer_digest=self.digests[1])
        with self.assertRaises(groups.GroupConflict):shared.propose(self.db,2,self.gid,g['revision'],'d4',1,shares,q['quote_id'],q['bindings'],bearer_digest=self.digests[2])
    def test_http_review_and_participant_approval(self):
        import asyncio,time,httpx
        from unittest.mock import patch
        from fastapi import FastAPI
        from backend import genie
        g=groups.inspect(self.db,1,self.gid);shares=[{'member_id':m['member_id'],'weight':1} for m in g['members']]
        q=shared.quote(self.db,1,self.gid,g['revision'],'d4',1,shares,bearer_digest=self.digests[1])
        payload={'expected_revision':g['revision'],'dish_id':'d4','quantity':1,'shares':shares,'quote_id':q['quote_id'],'expected_bindings':q['bindings']}
        sessions={f's{uid}':{'uid':uid,'token':f'shared-review-token-{uid}','expires_at':time.time()+300} for uid in (1,2,3)}
        app=FastAPI();app.include_router(genie.router);base='/api/genie/groups/'+self.gid+'/shared-dish/reviews'
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',trust_env=False,headers={'X-Twiggy-Request':'1'}) as client:
                self.assertEqual((await client.post(base,json=payload)).status_code,401)
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.post(base,json=payload)).status_code,409)
                client.cookies.set('twiggy_session','s1')
                created=(await client.post(base,json=payload)).json();rid=created['review_id']
                client.cookies.set('twiggy_session','s2')
                view=(await client.get(base+'/'+rid)).json()
                self.assertTrue(view['approval_required']);self.assertFalse(view['checkout_supported'])
                self.assertEqual((await client.post(base+'/'+rid+'/approve')).json()['status'],'APPROVED')
                self.assertEqual((await client.delete(base+'/'+rid+'/approval')).json()['status'],'REVOKED')
                self.assertTrue((await client.get(base+'/'+rid)).json()['approval_required'])
        with patch.object(genie,'DB',self.db),patch.object(genie,'SESSIONS',sessions):asyncio.run(exercise())

if __name__=='__main__':unittest.main()
