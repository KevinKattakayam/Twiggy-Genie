from hashlib import sha256
import threading
import unittest
from backend import collaborative_groups as groups, group_shared_dishes as shared, group_fractional_checkout as checkout, commerce
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture

class FractionalCheckoutTests(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        self.digests={uid:sha256(fixture.TOKENS[uid].encode()).hexdigest() for uid in (1,2,3)}
    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)
    def selection(self):
        g=groups.inspect(self.db,1,self.gid);shares=[{'member_id':m['member_id'],'weight':i+1} for i,m in enumerate(g['members'])]
        q=shared.quote(self.db,1,self.gid,g['revision'],'d4',1,shares,bearer_digest=self.digests[1])
        review=shared.propose(self.db,1,self.gid,g['revision'],'d4',1,shares,q['quote_id'],q['bindings'],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        return shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digests[1])
    def preview(self):
        revision=groups.inspect(self.db,1,self.gid)['revision']
        return checkout.preview(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,revision)
    def test_fractional_order_once_private_receipt_and_cancel(self):
        selected=self.selection();review=self.preview()
        self.assertEqual(review['snapshot']['total_paise'],20000)
        self.assertEqual([(i['dish_id'],i['quantity']) for i in review['snapshot']['items']],[('d4',1)])
        result=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        self.assertEqual(result['status'],'COMMITTED')
        self.assertTrue(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')['replayed'])
        own=[checkout.inspect(self.db,u,self.gid,review['checkout_id'],bearer_digest=self.digests[u]) for u in (1,2,3)]
        self.assertEqual(sum(x['my_shared_share']['cost_paise'] for x in own),20000)
        self.assertTrue(all(x['my_shared_share']['total_weight']==6 for x in own))
        self.assertTrue(all(x['my_shared_share']['dish_id']=='d4' and x['my_shared_share']['purchased_quantity']==1 for x in own))
        with self.assertRaises(groups.GroupConflict):checkout.inspect(self.db,999,self.gid,review['checkout_id'])
        self.assertEqual(commerce.track(self.db,1,result['order_id'],cancel=True,bearer_digest=self.digests[1])['state'],'CANCELLED')
        self.assertEqual(checkout.inspect(self.db,2,self.gid,review['checkout_id'],bearer_digest=self.digests[2])['order']['state'],'CANCELLED')
        with connect(self.db) as db:self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],1)
    def test_uneven_weights_and_odd_price_conserve_paise(self):
        import json
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']=20001
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(catalog),))
        state=groups.inspect(self.db,1,self.gid)
        shares=[{'member_id':m['member_id'],'weight':weight} for m,weight in zip(state['members'],(7,11,13))]
        quote=shared.quote(self.db,1,self.gid,state['revision'],'d4',1,shares,bearer_digest=self.digests[1])
        review=shared.propose(self.db,1,self.gid,state['revision'],'d4',1,shares,quote['quote_id'],quote['bindings'],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        shared.apply_fractional(self.db,1,self.gid,review,bearer_digest=self.digests[1])
        preview=self.preview()
        self.assertEqual(preview['snapshot']['total_paise'],20001)
        self.assertEqual(sum(item['quantity'] for item in preview['snapshot']['items']),1)
        checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')
        receipts=[checkout.inspect(self.db,u,self.gid,preview['checkout_id'],bearer_digest=self.digests[u]) for u in (1,2,3)]
        self.assertEqual(sum(receipt['my_shared_share']['cost_paise'] for receipt in receipts),20001)
        self.assertEqual({receipt['my_shared_share']['weight'] for receipt in receipts},{7,11,13})
    def test_stale_restriction_and_expiry_refuse_checkout(self):
        self.selection();review=self.preview()
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["milk"]',))
        with self.assertRaises(groups.GroupConflict):checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        with connect(self.db) as db:self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],0)
    def test_retire_selection_after_preview_then_make_a_new_selection(self):
        original=self.selection();preview=self.preview()
        revision=groups.inspect(self.db,1,self.gid)['revision']
        removed=shared.remove_fractional(self.db,1,self.gid,revision,original['selection_id'],bearer_digest=self.digests[1])
        self.assertEqual(removed['status'],'REMOVED')
        self.assertEqual(shared.inspect_fractional(self.db,1,self.gid,bearer_digest=self.digests[1])['status'],'NONE')
        with self.assertRaises(groups.GroupConflict):
            checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,preview['checkout_id'],'order')
        self.assertEqual(checkout.resolve(self.db,1,self.gid,preview['checkout_id'],bearer_digest=self.digests[1])['status'],'NOT_COMMITTED')
        replacement=self.selection();self.assertNotEqual(replacement['selection_id'],original['selection_id'])
        fresh=self.preview()
        result=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,fresh['checkout_id'],'order')
        self.assertEqual(result['status'],'COMMITTED')
        with connect(self.db) as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(db.execute('SELECT count(*) FROM group_fractional_selections_v1').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
    def test_reviewed_shared_repair_preserves_old_until_all_approve(self):
        original=self.selection();revision=groups.inspect(self.db,1,self.gid)['revision']
        members=groups.inspect(self.db,1,self.gid)['members']
        shares=[{'member_id':member['member_id'],'weight':weight} for member,weight in zip(members,(3,5,7))]
        quote=shared.quote(self.db,1,self.gid,revision,'d4',2,shares,bearer_digest=self.digests[1])
        review=shared.propose_replacement(self.db,1,self.gid,revision,original['selection_id'],'d4',2,shares,quote['quote_id'],quote['bindings'],bearer_digest=self.digests[1])['review_id']
        view=shared.inspect_review(self.db,2,self.gid,review,bearer_digest=self.digests[2])
        self.assertEqual(view['replacement']['selection_id'],original['selection_id'])
        self.assertEqual(view['replacement']['quantity'],1)
        with self.assertRaises(groups.GroupConflict):shared.replace_fractional(self.db,1,self.gid,review,original['selection_id'],bearer_digest=self.digests[1])
        self.assertEqual(shared.inspect_fractional(self.db,1,self.gid,bearer_digest=self.digests[1])['selection_id'],original['selection_id'])
        for uid in (1,2,3):shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        repaired=shared.replace_fractional(self.db,1,self.gid,review,original['selection_id'],bearer_digest=self.digests[1])
        self.assertEqual(repaired['status'],'REPLACED')
        draft=self.preview();self.assertEqual(draft['snapshot']['total_paise'],40000)
        self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')['status'],'COMMITTED')
        shares=[checkout.inspect(self.db,u,self.gid,draft['checkout_id'],bearer_digest=self.digests[u])['my_shared_share']['cost_paise'] for u in (1,2,3)]
        self.assertEqual(sum(shares),40000)
    def test_replacement_review_cannot_be_reused_for_another_selection(self):
        original=self.selection();revision=groups.inspect(self.db,1,self.gid)['revision']
        members=groups.inspect(self.db,1,self.gid)['members']
        shares=[{'member_id':member['member_id'],'weight':1} for member in members]
        quote=shared.quote(self.db,1,self.gid,revision,'d4',1,shares,bearer_digest=self.digests[1])
        ordinary=shared.propose(self.db,1,self.gid,revision,'d4',1,shares,quote['quote_id'],quote['bindings'],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):shared.approve_review(self.db,uid,self.gid,ordinary,bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):shared.replace_fractional(self.db,1,self.gid,ordinary,original['selection_id'],bearer_digest=self.digests[1])
    def test_changed_share_participants_require_prior_participant_approval(self):
        original=self.selection();state=groups.inspect(self.db,1,self.gid)
        old_members=state['members'];shares=[{'member_id':m['member_id'],'weight':weight} for m,weight in zip(old_members[:2],(4,7))]
        quote=shared.quote(self.db,1,self.gid,state['revision'],'d4',1,shares,bearer_digest=self.digests[1])
        review=shared.propose_replacement(self.db,1,self.gid,state['revision'],original['selection_id'],'d4',1,shares,quote['quote_id'],quote['bindings'],bearer_digest=self.digests[1])['review_id']
        # Find the account excluded by the new shares without relying on member ordering.
        with connect(self.db) as db:
            removed_uid=db.execute('SELECT user_id FROM collaborative_members_v1 WHERE group_id=? AND member_id=?',(self.gid,old_members[2]['member_id'])).fetchone()[0]
        view=shared.inspect_review(self.db,removed_uid,self.gid,review,bearer_digest=self.digests[removed_uid])
        self.assertTrue(view['approval_required']);self.assertEqual(next(s for s in view['shares'] if s['mine'])['cost_paise'],0)
        for uid in (1,2,3):
            if uid!=removed_uid:shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        with self.assertRaises(groups.GroupConflict):shared.replace_fractional(self.db,1,self.gid,review,original['selection_id'],bearer_digest=self.digests[1])
        shared.approve_review(self.db,removed_uid,self.gid,review,bearer_digest=self.digests[removed_uid])
        shared.replace_fractional(self.db,1,self.gid,review,original['selection_id'],bearer_digest=self.digests[1])
        draft=self.preview();result=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')
        self.assertEqual(result['status'],'COMMITTED')
        self.assertIsNone(checkout.inspect(self.db,removed_uid,self.gid,draft['checkout_id'],bearer_digest=self.digests[removed_uid])['my_shared_share'])
    def test_repair_unavailable_shared_dish_with_unfamiliar_catalog_item(self):
        import copy,json
        original=self.selection()
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            dish=next(d for r in catalog for d in r['dishes'] if d['id']=='d4')
            replacement=copy.deepcopy(dish);replacement['id']='unfamiliar-shared-dish';replacement['name']='Unfamiliar shared dish';replacement['price_paise']=21803
            dish['available']=False
            next(r for r in catalog if dish in r['dishes'])['dishes'].append(replacement)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(catalog),))
        self.assertEqual(shared.inspect_fractional(self.db,1,self.gid,bearer_digest=self.digests[1])['status'],'STALE')
        with self.assertRaises(groups.GroupConflict):self.preview()
        revision=groups.inspect(self.db,1,self.gid)['revision'];members=groups.inspect(self.db,1,self.gid)['members']
        shares=[{'member_id':member['member_id'],'weight':weight} for member,weight in zip(members,(2,5,9))]
        quote=shared.quote(self.db,1,self.gid,revision,replacement['id'],1,shares,bearer_digest=self.digests[1])
        self.assertEqual(quote['status'],'VERIFIED_QUOTE')
        review=shared.propose_replacement(self.db,1,self.gid,revision,original['selection_id'],replacement['id'],1,shares,quote['quote_id'],quote['bindings'],bearer_digest=self.digests[1])['review_id']
        for uid in (1,2,3):shared.approve_review(self.db,uid,self.gid,review,bearer_digest=self.digests[uid])
        shared.replace_fractional(self.db,1,self.gid,review,original['selection_id'],bearer_digest=self.digests[1])
        draft=self.preview();self.assertEqual(draft['snapshot']['items'][0]['dish_id'],replacement['id'])
        self.assertEqual(draft['snapshot']['total_paise'],21803)
        self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,draft['checkout_id'],'order')['status'],'COMMITTED')
    def test_retirement_migration_preserves_existing_checkout_evidence(self):
        import sqlite3
        from pathlib import Path
        migration_dir=Path(__file__).resolve().parents[1]/'migrations'
        db=sqlite3.connect(':memory:');db.execute('PRAGMA foreign_keys=ON')
        try:
            db.executescript('''CREATE TABLE collaborative_groups_v1(group_id TEXT PRIMARY KEY);
                CREATE TABLE group_shared_reviews_v1(review_id TEXT PRIMARY KEY);
                CREATE TABLE users(id INTEGER PRIMARY KEY);
                CREATE TABLE confirmations(token_hash TEXT PRIMARY KEY);
                CREATE TABLE orders(id TEXT PRIMARY KEY);''')
            db.executescript((migration_dir/'042_fractional_group_selections.sql').read_text())
            db.executescript((migration_dir/'044_fractional_checkout.sql').read_text())
            db.executescript("INSERT INTO collaborative_groups_v1 VALUES('g'); INSERT INTO group_shared_reviews_v1 VALUES('r'); INSERT INTO users VALUES(1); INSERT INTO confirmations VALUES('c');")
            db.execute('INSERT INTO group_fractional_selections_v1 VALUES(?,?,?,?,?,?)',('s','g','r',3,'{}',1))
            db.execute('INSERT INTO group_fractional_checkouts_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',('x','g','s',1,3,'{}','{}','digest','null','session','bearer','c','FENCED',0,None,1))
            db.commit();db.execute('BEGIN IMMEDIATE')
            statement=''
            for line in (migration_dir/'045_shared_selection_retirement.sql').read_text().splitlines(keepends=True):
                statement+=line
                if sqlite3.complete_statement(statement):db.execute(statement);statement=''
            db.commit()
            self.assertEqual(db.execute('SELECT selection_id,state,evidence_sha256 FROM group_fractional_checkouts_v1').fetchone(),('s','FENCED','digest'))
            self.assertEqual(db.execute('SELECT active FROM group_fractional_selections_v1').fetchone(),(1,))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
        finally:db.close()
    def test_personal_item_same_as_shared_is_counted_once_per_purchase(self):
        state=groups.inspect(self.db,1,self.gid)
        groups.select(self.db,1,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d4','quantity':1,'locked':True}])
        self.selection();review=self.preview()
        self.assertEqual(review['snapshot']['total_paise'],40000)
        self.assertEqual([(i['dish_id'],i['quantity']) for i in review['snapshot']['items']],[('d4',2)])
        result=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        self.assertEqual(result['status'],'COMMITTED')

    def test_existing_personal_selection_and_receipt_tamper(self):
        state=groups.inspect(self.db,1,self.gid)
        groups.select(self.db,1,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'d1','quantity':1,'locked':True}])
        self.selection();review=self.preview()
        self.assertEqual(review['snapshot']['total_paise'],44900)
        result=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        own=checkout.inspect(self.db,1,self.gid,review['checkout_id'],bearer_digest=self.digests[1])
        self.assertEqual(own['my_items'][0]['dish_id'],'d1')
        self.assertEqual(own['my_subtotal_paise'],24900+own['my_shared_share']['cost_paise'])
        with connect(self.db) as db:db.execute("UPDATE group_fractional_checkouts_v1 SET evidence='{}' WHERE checkout_id=?",(review['checkout_id'],))
        self.assertEqual(checkout.status(self.db,1,self.gid,review['checkout_id'],bearer_digest=self.digests[1])['status'],'UNKNOWN')
        with self.assertRaises(groups.GroupConflict):checkout.inspect(self.db,1,self.gid,review['checkout_id'],bearer_digest=self.digests[1])
    def test_fractional_and_personal_items_preserve_multi_restaurant_partitions(self):
        import copy,json
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            second=copy.deepcopy(catalog[0]);second['id']='different-venue';second['name']='Different Venue'
            second['dishes']=[copy.deepcopy(next(d for d in second['dishes'] if d['id']=='d4'))]
            second['dishes'][0]['id']='different-dish';catalog.append(second)
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        state=groups.inspect(self.db,1,self.gid)
        groups.set_restaurant_policy(self.db,1,self.gid,state['revision'],True)
        state=groups.inspect(self.db,1,self.gid)
        groups.select(self.db,1,self.gid,state['revision'],state['selection_revision'],[{'dish_id':'different-dish','quantity':1,'locked':True}])
        self.selection();review=self.preview()
        self.assertEqual(len(review['snapshot']['restaurant_partitions']),2)
        self.assertEqual(sum(x['subtotal_paise'] for x in review['snapshot']['restaurant_partitions']),review['snapshot']['total_paise'])
        result=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        own=checkout.inspect(self.db,1,self.gid,review['checkout_id'],bearer_digest=self.digests[1])
        self.assertEqual(own['status'],'COMMITTED');self.assertEqual(len(own['order']['restaurant_orders']),2)
        self.assertEqual(checkout.status(self.db,2,self.gid,review['checkout_id'],bearer_digest=self.digests[2])['status'],'COMMITTED')
    def test_explicit_combined_high_value_confirmation(self):
        with connect(self.db) as db:
            db.execute('UPDATE users SET budget=10000')
            import json
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in catalog for d in r['dishes'] if d['id']=='d4')['price_paise']=210000
            db.execute('UPDATE development_catalog SET restaurants=?',(commerce.canonical(catalog),))
        state=groups.inspect(self.db,1,self.gid);groups.set_budget(self.db,1,self.gid,state['revision'],1000000,shared=True)
        self.selection();review=self.preview();self.assertTrue(review['high_value_approval_required'])
        step=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        self.assertEqual(step['status'],'HIGH_VALUE_APPROVAL_REQUIRED')
        with self.assertRaises(groups.GroupConflict):checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'high_value',step['total_paise']-1)
        self.assertEqual(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'high_value',step['total_paise'])['status'],'COMMITTED')
    def test_http_preview_approval_and_private_status(self):
        import asyncio,time,httpx
        from unittest.mock import patch
        from fastapi import FastAPI
        from backend import genie
        self.selection();revision=groups.inspect(self.db,1,self.gid)['revision']
        sessions={f's{uid}':{'uid':uid,'token':fixture.TOKENS[uid],'expires_at':time.time()+300} for uid in (1,2,3)}
        app=FastAPI();app.include_router(genie.router);prefix='/api/genie/groups/'+self.gid+'/fractional-checkout'
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',trust_env=False) as client:
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.post(prefix,json={'expected_revision':revision},headers={'X-Twiggy-Request':'1'})).status_code,409)
                client.cookies.set('twiggy_session','s1')
                self.assertEqual((await client.post(prefix,json={'expected_revision':revision})).status_code,403)
                response=await client.post(prefix,json={'expected_revision':revision},headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.status_code,200);ident=response.json()['checkout_id']
                self.assertEqual((await client.get(prefix+'/'+ident+'/status')).json()['status'],'UNKNOWN')
                response=await client.post(prefix+'/'+ident+'/approve',json={'stage':'order'},headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.status_code,200);self.assertEqual(response.json()['status'],'COMMITTED')
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.get(prefix+'/'+ident+'/status')).json()['status'],'COMMITTED')
                self.assertEqual((await client.get(prefix+'/'+ident)).json()['receipt_status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        with patch.object(genie,'DB',self.db),patch.object(genie,'SESSIONS',sessions):asyncio.run(exercise())
    def test_parallel_approval_creates_one_order(self):
        self.selection();review=self.preview();gate=threading.Barrier(2);results=[];errors=[]
        def submit():
            try:gate.wait(timeout=5);results.append(checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order'))
            except Exception as exc:errors.append(type(exc).__name__)
        workers=[threading.Thread(target=submit) for _ in range(2)]
        for worker in workers:worker.start()
        for worker in workers:worker.join(10)
        self.assertFalse(any(worker.is_alive() for worker in workers));self.assertEqual(errors,[])
        self.assertEqual(len({r['order_id'] for r in results}),1);self.assertEqual(sorted(r['replayed'] for r in results),[False,True])

    def test_recovery_fences_absent_checkout_and_preserves_owner_isolation(self):
        self.selection();review=self.preview();ident=review['checkout_id']
        self.assertEqual(checkout.recent(self.db,2,self.gid,bearer_digest=self.digests[2])['checkouts'],[])
        with self.assertRaises(groups.GroupConflict):checkout.resolve(self.db,2,self.gid,ident,bearer_digest=self.digests[2])
        self.assertEqual(checkout.resolve(self.db,1,self.gid,ident,bearer_digest=self.digests[1])['status'],'NOT_COMMITTED')
        self.assertEqual(checkout.resolve(self.db,1,self.gid,ident,bearer_digest=self.digests[1])['status'],'NOT_COMMITTED')
        with self.assertRaises(groups.GroupConflict):checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,ident,'order')
        with connect(self.db) as db:self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],0)
        self.assertEqual(self.preview()['status'],'REVIEW')

    def test_recovery_and_placement_serialize_without_duplicate_effects(self):
        self.selection();review=self.preview();ident=review['checkout_id'];gate=threading.Barrier(2);out={}
        def place():
            gate.wait(timeout=5)
            try:out['place']=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,ident,'order')['status']
            except groups.GroupConflict:out['place']='REJECTED'
        def resolve():
            gate.wait(timeout=5);out['resolve']=checkout.resolve(self.db,1,self.gid,ident,bearer_digest=self.digests[1])['status']
        workers=[threading.Thread(target=place),threading.Thread(target=resolve)]
        for worker in workers:worker.start()
        for worker in workers:worker.join(10)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertIn((out.get('place'),out.get('resolve')),[('COMMITTED','COMMITTED'),('REJECTED','NOT_COMMITTED')])
        with connect(self.db) as db:self.assertEqual(db.execute('select count(*) from orders').fetchone()[0],int(out['place']=='COMMITTED'))

    def test_recent_receipts_and_cancellation_identity_are_owner_scoped(self):
        self.selection();review=self.preview();ident=review['checkout_id']
        order=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,ident,'order')['order_id']
        self.assertEqual(checkout.recent(self.db,2,self.gid,bearer_digest=self.digests[2])['checkouts'],[{'checkout_id':ident,'status':'COMMITTED'}])
        self.assertEqual(checkout.order_for_cancellation(self.db,1,self.gid,ident,bearer_digest=self.digests[1])['order_id'],order)
        with self.assertRaises(groups.GroupConflict):checkout.order_for_cancellation(self.db,2,self.gid,ident,bearer_digest=self.digests[2])
        with self.assertRaises(groups.GroupConflict):checkout.recent(self.db,999,self.gid)

    def test_customer_routes_enforce_host_authority_for_resolution_and_cancel(self):
        import asyncio,time,httpx
        from unittest.mock import patch,AsyncMock
        from fastapi import FastAPI
        from backend import genie
        self.selection();review=self.preview();ident=review['checkout_id']
        sessions={f's{uid}':{'uid':uid,'token':fixture.TOKENS[uid],'expires_at':time.time()+300} for uid in (1,2,3)}
        app=FastAPI();app.include_router(genie.router);prefix='/api/genie/groups/'+self.gid
        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',trust_env=False) as client:
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.post(prefix+'/fractional-checkout/'+ident+'/resolve',headers={'X-Twiggy-Request':'1'})).status_code,409)
                client.cookies.set('twiggy_session','s1')
                placed=checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,ident,'order')
                client.cookies.set('twiggy_session','s2')
                self.assertEqual((await client.get(prefix+'/fractional-checkouts')).json()['checkouts'][0]['status'],'COMMITTED')
                self.assertEqual((await client.post(prefix+'/fractional-checkout/'+ident+'/cancel',headers={'X-Twiggy-Request':'1'})).status_code,409)
                client.cookies.set('twiggy_session','s1')
                response=await client.post(prefix+'/fractional-checkout/'+ident+'/cancel',headers={'X-Twiggy-Request':'1'})
                self.assertEqual(response.json()['status'],'OK')
                self.assertEqual(cancel.await_args.args[1].order_id,placed['order_id'])
        cancel=AsyncMock(return_value={'status':'OK'})
        with patch.object(genie,'DB',self.db),patch.object(genie,'SESSIONS',sessions),patch.object(genie,'order',cancel):asyncio.run(exercise())

if __name__=='__main__':unittest.main()
