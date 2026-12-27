"""Independent synthetic checks for non-authorizing shared-dish quotations."""
from hashlib import sha256
import json
import unittest
from backend import collaborative_groups as groups, group_shared_dishes as shared
from backend.dev_api import connect
from backend.tests import test_group_allocation_v6 as fixture


class SharedDishQuoteTests(unittest.TestCase):
    def setUp(self):
        fixture.GroupAllocationTest.setUp(self)
        with connect(self.db) as db:
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(b'host-token').hexdigest(),1))
        self.bearer=sha256(b'host-token').hexdigest()
    def tearDown(self):fixture.GroupAllocationTest.tearDown(self)
    def request(self):
        group=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':1} for m in group['members']]
        return group['revision'],shares
    def test_exact_cost_and_stable_tie_rounding(self):
        revision,shares=self.request()
        result=shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)
        self.assertEqual(result['status'],'VERIFIED_QUOTE')
        self.assertEqual(sum(s['cost_paise'] for s in result['shares']),20000)
        self.assertEqual([s['cost_paise'] for s in result['shares']],[6667,6667,6666])
        self.assertEqual(result['authorization'],'NOT_GRANTED')
        self.assertFalse(result['checkout_supported'])
        reverse=shared.quote(self.db,1,self.gid,revision,'d4',1,list(reversed(shares)),bearer_digest=self.bearer)
        self.assertEqual(result['quote_id'],reverse['quote_id'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM collaborative_selections_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
    def test_costs_have_no_rounding_leak_even_at_boundaries(self):
        shares=[{'member_id':c*20,'weight':w} for c,w in [('a',1),('b',3),('c',9)]]
        for amount in (0,1,2,13,101,99999999):
            result=shared.allocate_cost(amount,shares)
            self.assertEqual(sum(s['cost_paise'] for s in result),amount)
            self.assertEqual(result,shared.allocate_cost(amount,list(reversed(shares))))
        with self.assertRaises(groups.GroupConflict):shared.allocate_cost(10,[shares[0],shares[0]])
        with self.assertRaises(groups.GroupConflict):shared.allocate_cost(10,[shares[0],{**shares[1],'weight':True}])
    def test_restrictions_authority_and_no_private_policy_disclosure(self):
        revision,shares=self.request()
        with self.assertRaises(groups.GroupConflict):shared.quote(self.db,2,self.gid,revision,'d4',1,shares)
        with self.assertRaises(groups.GroupConflict):shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest='revoked')
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
        result=shared.quote(self.db,1,self.gid,revision,'d1',1,shares,bearer_digest=self.bearer)
        self.assertEqual(result['status'],'INVALID');self.assertNotIn('milk',str(result))
        with connect(self.db) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=2',('[]',))
            db.execute('UPDATE users SET diet=? WHERE id=2',('jain',))
        self.assertNotEqual(shared.quote(self.db,1,self.gid,revision,'d1',1,shares,bearer_digest=self.bearer)['status'],'VERIFIED_QUOTE')
    def test_budget_counts_existing_selections_and_shared_purchase(self):
        state=groups.inspect(self.db,2,self.gid)
        groups.select(self.db,2,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        revision,shares=self.request()
        result=shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)
        self.assertEqual(result['status'],'VERIFIED_QUOTE')
        self.assertEqual(result['existing_subtotal_paise'],20000)
        self.assertEqual(result['proposed_group_subtotal_paise'],40000)
        with connect(self.db) as db:db.execute('UPDATE collaborative_members_v1 SET budget_paise=20000 WHERE group_id=? AND user_id=2',(self.gid,))
        self.assertEqual(shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)['reason'],'participant_budget')
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=2',(self.gid,)).fetchone(),(1,1))

    def test_group_budget_and_unavailable_dish_are_rejected(self):
        revision,shares=self.request()
        groups.set_budget(self.db,1,self.gid,revision,19999,shared=True)
        revision,shares=self.request()
        self.assertEqual(shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)['reason'],'shared_budget')
        groups.set_budget(self.db,1,self.gid,revision,100000,shared=True)
        revision,shares=self.request()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['available']=False
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(catalog),))
        self.assertEqual(shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)['status'],'INVALID')
    def test_stale_and_uncertain_catalog_fail_closed(self):
        revision,shares=self.request()
        original=shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(catalog),))
        self.assertEqual(shared.quote(self.db,1,self.gid,revision,'d4',1,shares,expected_bindings=original['bindings'],bearer_digest=self.bearer)['status'],'STALE')
        self.assertEqual(shared.quote(self.db,1,self.gid,revision,'missing',1,shares,bearer_digest=self.bearer)['status'],'UNKNOWN')
        state=groups.inspect(self.db,1,self.gid)
        groups.set_budget(self.db,1,self.gid,state['revision'],99999,shared=True)
        with self.assertRaises(groups.GroupConflict):shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)

    def test_account_change_invalidates_previous_binding(self):
        revision,shares=self.request()
        quote=shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.bearer)
        with connect(self.db) as db:db.execute('UPDATE users SET diet=? WHERE id=2',('jain',))
        self.assertEqual(shared.quote(self.db,1,self.gid,revision,'d4',1,shares,expected_bindings=quote['bindings'],bearer_digest=self.bearer)['status'],'STALE')

    def test_http_route_requires_session_and_host_and_returns_non_authorizing_quote(self):
        import asyncio
        import time
        import httpx
        from unittest.mock import patch
        from fastapi import FastAPI
        from backend import genie
        participant_token='participant-token'
        with connect(self.db) as db:
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',(sha256(participant_token.encode()).hexdigest(),2))
        session={'uid':1,'token':'host-token','expires_at':time.time()+300}
        participant={'uid':2,'token':participant_token,'expires_at':time.time()+300}
        revision,shares=self.request();payload={'expected_revision':revision,'dish_id':'d4','quantity':1,'shares':shares}
        app=FastAPI();app.include_router(genie.router)
        async def exercise():
            url='/api/genie/groups/'+self.gid+'/shared-dish/quote'
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',trust_env=False) as client:
                self.assertEqual((await client.post(url,json=payload,headers={'X-Twiggy-Request':'1'})).status_code,401)
                client.cookies.set('twiggy_session','participant')
                self.assertEqual((await client.post(url,json=payload,headers={'X-Twiggy-Request':'1'})).status_code,409)
                client.cookies.set('twiggy_session','host')
                self.assertEqual((await client.post(url,json=payload)).status_code,403)
                response=await client.post(url,json=payload,headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['status'],'VERIFIED_QUOTE')
                self.assertEqual(response.json()['authorization'],'NOT_GRANTED')
        with patch.object(genie,'DB',self.db),patch.object(genie,'SESSIONS',{'host':session,'participant':participant}):
            asyncio.run(exercise())

if __name__=='__main__':unittest.main()
