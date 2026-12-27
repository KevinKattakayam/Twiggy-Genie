import copy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from backend import commerce, proposals
from backend.dev_api import initialize, connect

FIXTURE = json.loads((Path(__file__).parents[2] / 'data/fixtures/restaurants.json').read_text())['restaurants']

class CommerceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / 'db.sqlite3')
        initialize(self.db)
        with connect(self.db) as db:
            db.execute('CREATE TABLE cart_items (user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)', [(1,'veg','["peanut"]','Pune',500),(2,'veg','[]','Pune',500),(3,'veg','[]','Pune',5000)])
        commerce.setup(self.db, FIXTURE)
        self.fixtures = copy.deepcopy(FIXTURE)

    def tearDown(self):
        self.tmp.cleanup()

    def sync_catalog(self):
        with connect(self.db) as db:
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (commerce.canonical(self.fixtures),))

    def update(self, user=1, dish='d4', quantity=1, op='add', replace=None, budget=None, allergens=None, eta=None, reset=False):
        self.sync_catalog()
        return commerce.update_cart(self.db,user,self.fixtures,dish,quantity,op,replace,budget,allergens,eta,reset)

    def preview(self, user=1, now=1000):
        self.sync_catalog()
        return commerce.preview(self.db,user,self.fixtures,now)

    def place(self, token, user=1, ack=None, now=1001):
        self.sync_catalog()
        return commerce.place(self.db,user,self.fixtures,token,ack,now)

    def test_ambiguous_listing_cannot_supply_a_checkout_price(self):
        self.update()
        duplicate=copy.deepcopy(next(d for r in self.fixtures for d in r['dishes'] if d['id']=='d4'))
        duplicate['price_paise']+=1
        self.fixtures[0]['dishes'].append(duplicate)
        self.sync_catalog()
        cart=commerce.view(self.db,1,self.fixtures)
        self.assertFalse(cart['checkout_ready'])
        self.assertIsNone(cart['items'][0]['listed_unit_price_paise'])
        with self.assertRaisesRegex(commerce.Rejected,'ambiguous'):
            self.preview()

    def test_checkout_evidence_binds_exact_approval_and_execution(self):
        self.update(user=3, quantity=11)
        preview = self.preview(user=3)
        token = preview['confirmation_id']
        placed = self.place(token, user=3, ack=preview['preview']['total_paise'])
        order_id = placed['order_id']
        evidence = placed['decision_evidence']
        self.assertEqual(evidence['status'], 'VERIFIED_AGAINST_REVIEWED_CHECKOUT')
        self.assertEqual(evidence['approval'], 'EXACT_TOTAL_ACKNOWLEDGED')
        self.assertEqual(evidence['authorization'], 'NOT_GRANTED')
        recovered = commerce.find_order_by_confirmation(self.db, 3, token)
        self.assertEqual(recovered['decision_evidence'], evidence)
        self.assertIsNone(commerce.find_order_by_confirmation(self.db, 1, token))
        cancelled = commerce.track(self.db, 3, order_id, now=1002, cancel=True)
        self.assertEqual(cancelled['decision_evidence']['execution'], 'CANCELLED')
        with connect(self.db) as db:
            snapshot, ref = db.execute('SELECT snapshot,confirmation_hash FROM orders WHERE id=?', (order_id,)).fetchone()
            changed = json.loads(snapshot)
            changed['items'][0]['name'] = 'Edited dish listing'
            raw = commerce.canonical(changed)
            db.execute('UPDATE orders SET snapshot=? WHERE id=?', (raw, order_id))
            db.execute('UPDATE confirmations SET snapshot=? WHERE token_hash=?', (raw, ref))
        checked = commerce.track(self.db, 3, order_id, now=1003)
        self.assertEqual(checked['decision_evidence']['status'], 'INCONSISTENT_EVIDENCE')

    def test_missing_revision_history_rejects_pending_checkout(self):
        self.update(dish='d4')
        token=self.preview()['confirmation_id']
        with connect(self.db) as db:
            db.execute('DELETE FROM catalog_revision_history')
        with self.assertRaises(commerce.Rejected):
            self.place(token)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(commerce.rows(db,1),{'d4':1})

    def test_reverted_catalog_invalidates_reviewed_repair_and_fresh_review_works(self):
        self.update(dish='d4')
        self.fixtures[0]['dishes'][3]['available'] = False
        self.sync_catalog()
        review = proposals.create(self.db, 1, 'repair', [['d1','d4']])['proposals'][0]
        with connect(self.db) as db:
            original = db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
            before = db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
            modified = json.loads(original)
            modified[0]['dishes'][0]['price_paise'] += 1
            db.execute('UPDATE development_catalog SET restaurants=?', (commerce.canonical(modified),))
            db.execute('UPDATE development_catalog SET restaurants=?', (original,))
            after = db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
        self.assertEqual(after, (before[0], before[1]+2))
        with self.assertRaises(commerce.Rejected):
            proposals.apply(self.db, 1, review['proposal_id'])
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'][0]['dish_id'], 'd4')
        fresh = proposals.create(self.db, 1, 'repair', [['d1','d4']])['proposals'][0]
        result = proposals.apply(self.db, 1, fresh['proposal_id'])
        self.assertEqual(result['items'][0]['dish_id'], 'd1')

    def test_repair_impact_is_reviewed_and_stale_catalog_rejected(self):
        self.update(dish='d4')
        self.fixtures[0]['dishes'][3]['available'] = False
        self.sync_catalog()
        review = proposals.create(self.db, 1, 'repair', [['d1','d4']])['proposals'][0]
        impact = review['review']['impact']
        self.assertTrue(impact['approval_required'])
        self.assertEqual(impact['cart_version'], 1)
        self.assertEqual([(c['dish_id'],c['before_quantity'],c['after_quantity']) for c in impact['changes']],
                         [('d1',0,1),('d4',1,0)])
        self.assertIsNone(impact['subtotal_delta_paise'])
        self.assertIsNotNone(impact['trigger'])
        self.assertEqual(impact['constraints']['profile_allergens'], ['peanut'])
        self.fixtures[0]['dishes'][0]['price_paise'] += 100
        self.sync_catalog()
        with self.assertRaises(commerce.Rejected):
            proposals.apply(self.db, 1, review['proposal_id'])
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'][0]['dish_id'], 'd4')

    def test_repair_evidence_preserves_valid_portion_and_requires_review(self):
        self.update(user=2,dish='d4'); self.update(user=2,dish='d1')
        old_preview=self.preview(user=2)['confirmation_id']
        changed=commerce.update_cart(self.db,2,self.fixtures,'',1,'restrict',None,None,None,None,False,
                                     expected_cart_version=2,request_diet='jain')
        self.assertFalse(changed['checkout_ready'])
        review=proposals.create(self.db,2,'repair',[['d1','d4'],['d1','d4']],expected_cart_version=3)['proposals'][0]
        impact=review['review']['impact']; checks={x['dish_id']:x for x in impact['individual_checks']}
        self.assertEqual(checks['d4']['status'],'VERIFIED')
        self.assertNotEqual(checks['d1']['status'],'VERIFIED')
        self.assertEqual(impact['whole_cart_status'],'REQUIRES_REVIEW')
        self.assertEqual(impact['before_listed_subtotal_paise'],44900)
        self.assertEqual(impact['after_food_subtotal_paise'],40000)
        self.assertEqual(impact['listed_subtotal_delta_paise'],-4900)
        self.assertEqual(next(x for x in impact['changes'] if x['dish_id']=='d4')['preserved_quantity'],1)
        with connect(self.db) as db: self.assertEqual(commerce.rows(db,2),{'d1':1,'d4':1})
        with self.assertRaises(commerce.Rejected): self.place(old_preview,user=2)
        applied=proposals.apply(self.db,2,review['proposal_id'])
        self.assertEqual([(x['dish_id'],x['quantity']) for x in applied['items']],[('d4',2)])
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,2,review['proposal_id'])

    def test_repair_fails_closed_if_independent_verifier_is_unknown(self):
        self.update(user=2,dish='d4')
        unknown={'status':'UNKNOWN','reasons':['allergen_data_unknown'],'subtotal_paise':None}
        with patch('backend.proposals.allocation_verifier.verify',return_value=unknown):
            result=proposals.create(self.db,2,'repair',[['d1','d4']])
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertEqual(result['proposals'],[])
        review=proposals.create(self.db,2,'repair',[['d1','d4']])['proposals'][0]
        with patch('backend.proposals.allocation_verifier.verify',return_value=unknown):
            with self.assertRaises(commerce.Rejected): proposals.apply(self.db,2,review['proposal_id'])
        with connect(self.db) as db: self.assertEqual(commerce.rows(db,2),{'d4':1})

    def test_availability_provenance_change_invalidates_preview(self):
        d = self.fixtures[0]['dishes'][3]
        d['availability_source'] = 'simulated-listed'
        self.update()
        confirmation = self.preview()['confirmation_id']
        d['availability_source'] = 'source'
        with self.assertRaises(commerce.Rejected):
            self.place(confirmation)
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'][0]['quantity'], 1)

    def test_unknown_availability_blocks_preview_after_policy_change(self):
        d = self.fixtures[0]['dishes'][3]
        d['availability_source'] = 'simulated-listed'
        self.update()
        confirmation = self.preview()['confirmation_id']
        d['available'] = None
        d['availability_source'] = 'unknown'
        with self.assertRaises(commerce.Rejected):
            self.place(confirmation)

    def test_spice_evidence_change_invalidates_preview(self):
        dish = self.fixtures[0]['dishes'][3]
        dish['spice_level'] = 4
        self.update()
        preview = self.preview()
        self.assertEqual(preview['preview']['items'][0]['spice_level'], 4)
        dish['spice_level'] = 2
        with self.assertRaises(commerce.Rejected):
            self.place(preview['confirmation_id'])

    def test_numeric_order_spice_persists_and_is_enforced_at_cart_preview_and_place(self):
        from backend import accounts, recovery
        self.update(dish='d4')
        recovery.setup(self.db)
        accounts.migration(self.db); accounts.migration(self.db)
        restricted = commerce.update_cart(self.db,1,self.fixtures,'',1,'restrict',None,None,None,None,False,
            expected_cart_version=1,min_spice_level=4,max_spice_level=5)
        self.assertEqual((restricted['constraints']['min_spice_level'],restricted['constraints']['max_spice_level']),(4,5))
        self.assertFalse(restricted['checkout_ready'])
        with self.assertRaises(commerce.Rejected): commerce.preview(self.db,1,self.fixtures,1000)
        with self.assertRaises(commerce.Rejected): commerce.update_cart(self.db,1,self.fixtures,'d4',1,'set',None,None,None,None,False,expected_cart_version=2)
        self.fixtures[0]['dishes'][3]['spice_level'] = 0
        self.sync_catalog()
        with self.assertRaises(commerce.Rejected): commerce.update_cart(self.db,1,self.fixtures,'d4',1,'set',None,None,None,None,False,expected_cart_version=2)
        self.fixtures[0]['dishes'][3]['spice_level'] = 4
        self.sync_catalog()
        current = commerce.update_cart(self.db,1,self.fixtures,'d4',1,'set',None,None,None,None,False,expected_cart_version=2)
        self.assertNotIn('review_reason',current)
        preview = commerce.preview(self.db,1,self.fixtures,1001)
        self.assertEqual(preview['preview']['constraints']['min_spice_level'],4)
        self.fixtures[0]['dishes'][3]['spice_level'] = 3
        self.sync_catalog()
        with self.assertRaises(commerce.Rejected): self.place(preview['confirmation_id'],now=1002)

    def test_maximum_only_spice_restriction_survives_reload_and_rejects_hotter_dish(self):
        self.fixtures[0]['dishes'][3]['spice_level'] = 4
        self.sync_catalog()
        result = commerce.update_cart(self.db, 1, self.fixtures, '', 1, 'restrict', None, None, None, None, False,
                                      expected_cart_version=0, max_spice_level=2)
        self.assertEqual(result['constraints']['max_spice_level'], 2)
        restored = commerce.view(self.db, 1, self.fixtures)
        self.assertIsNone(restored['constraints']['min_spice_level'])
        self.assertEqual(restored['constraints']['max_spice_level'], 2)
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.db, 1, self.fixtures, 'd4', 1, 'add', None, None, None, None, False,
                                 expected_cart_version=restored['cart_version'])
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'], [])

    def test_numeric_spice_range_review_and_removal(self):
        self.fixtures[0]['dishes'][3]['spice_level'] = 3
        self.sync_catalog()
        review = proposals.create(self.db,1,'spice',min_spice_level=2,max_spice_level=4)
        saved = proposals.apply(self.db,1,review['proposals'][0]['proposal_id'])
        self.assertEqual((saved['constraints']['min_spice_level'],saved['constraints']['max_spice_level']),(2,4))
        self.update(dish='d4')
        clear = proposals.create(self.db,1,'clear_spice')
        removed = proposals.apply(self.db,1,clear['proposals'][0]['proposal_id'])
        self.assertIsNone(removed['constraints']['min_spice_level'])
        self.assertIsNone(removed['constraints']['max_spice_level'])
        version = removed['cart_version']
        with self.assertRaises(commerce.Rejected): commerce.update_cart(self.db,1,self.fixtures,'',1,'restrict',None,None,None,None,False,
            expected_cart_version=version,min_spice_level=4,max_spice_level=2)
        self.assertEqual(commerce.view(self.db,1,self.fixtures)['cart_version'],version)

    def test_catalog_spice_change_invalidates_numeric_spice_proposal(self):
        self.fixtures[0]['dishes'][3]['spice_level'] = 4
        self.sync_catalog()
        review = proposals.create(self.db,1,'spice',min_spice_level=4,max_spice_level=5)
        token = review['proposals'][0]['proposal_id']
        self.fixtures[0]['dishes'][3]['spice_level'] = 5
        self.sync_catalog()
        with self.assertRaisesRegex(commerce.Rejected, 'catalog changed'):
            proposals.apply(self.db,1,token)
        self.assertIsNone(commerce.view(self.db,1,self.fixtures)['constraints']['min_spice_level'])

    def test_version_fence_serializes_with_inflight_edit(self):
        def edit():
            try:
                commerce.update_cart(self.db,1,self.fixtures,'d4',1,'add',None,None,None,None,False,expected_cart_version=0)
                return 'OK'
            except commerce.Rejected:
                return 'REJECTED'
        def fence():
            return commerce.update_cart(self.db,1,self.fixtures,'',1,'fence',None,None,None,None,False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(edit), pool.submit(fence)
            outcome, observed = first.result(), second.result()
        self.assertIn(outcome, {'OK','REJECTED'})
        self.assertEqual([(i['dish_id'],i['quantity']) for i in observed['items']], [('d4',1)] if outcome == 'OK' else [])
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.db,1,self.fixtures,'d4',1,'add',None,None,None,None,False,expected_cart_version=0)
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.db,1,self.fixtures,'',1,'fence',None,50000,None,None,False)

    def test_cart_constraints_and_atomic_replacement(self):
        self.update(dish='d1')
        before = commerce.view(self.db,1,self.fixtures)
        with self.assertRaises(commerce.Rejected): self.update(dish='d2', op='replace', replace='d1')
        self.assertEqual(commerce.view(self.db,1,self.fixtures), before)
        with self.assertRaises(commerce.Rejected): self.update(dish='d3')
        with self.assertRaises(commerce.Rejected): self.update(dish='d1', quantity=3, op='set')
        self.assertEqual(commerce.view(self.db,1,self.fixtures), before)
        self.update(dish='d4', op='replace', replace='d1', allergens=['milk'])
        self.assertEqual(commerce.view(self.db,1,self.fixtures)['items'][0]['dish_id'], 'd4')
        with self.assertRaises(commerce.Rejected): self.update(dish='d1')
        self.update(dish='d4', quantity=2, op='set')
        self.assertEqual(commerce.view(self.db,1,self.fixtures)['total_paise'], 40000)
        self.update(dish='d4', op='remove')
        self.assertEqual(commerce.view(self.db,1,self.fixtures)['items'], [])
        self.assertEqual(commerce.view(self.db,2,self.fixtures)['items'], [])

    def test_invalid_cart_listings_are_not_a_checkout_quote(self):
        self.update(dish='d1')
        self.update(dish='d4')
        self.fixtures[0]['dishes'][0]['price_paise'] = 32000
        self.sync_catalog()
        cart = commerce.view(self.db, 1, self.fixtures)
        self.assertFalse(cart['checkout_ready'])
        self.assertIsNone(cart['total_paise'])
        self.assertIsNone(cart['subtotal_paise'])
        self.assertEqual(cart['listed_subtotal_paise'], 52000)
        self.assertEqual([i['listed_unit_price_paise'] for i in cart['items']], [32000, 20000])
        self.assertTrue(all(i['unit_price_paise'] is None for i in cart['items']))
        with self.assertRaises(commerce.Rejected): self.preview()
        self.fixtures[0]['dishes'][0]['price_paise'] = None
        self.sync_catalog()
        cart = commerce.view(self.db, 1, self.fixtures)
        self.assertIsNone(cart['listed_subtotal_paise'])
        self.assertIsNone(cart['items'][0]['listed_unit_price_paise'])
        self.assertEqual(cart['items'][1]['listed_unit_price_paise'], 20000)
        with self.assertRaises(commerce.Rejected): self.update(eta=30)

    def test_order_restrictions_survive_and_block_stale_checkout(self):
        self.update(user=2, dish='d2')  # peanut dish, profile has no allergens
        stale = self.preview(user=2)['confirmation_id']
        restricted = commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None, None,
                                          ['groundnut'], None, False, request_diet='veg')
        self.assertFalse(restricted['checkout_ready'])
        self.assertEqual(restricted['constraints']['request_allergens'], ['peanut'])
        self.assertEqual(restricted['constraints']['request_diet'], 'veg')
        with self.assertRaises(commerce.Rejected): self.place(stale, user=2)
        with self.assertRaises(commerce.Rejected): self.preview(user=2)
        self.update(user=2, dish='d2', op='remove')
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d2')
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d3')
        self.update(user=2, dish='d4')
        snap = self.preview(user=2)['preview']
        self.assertEqual(snap['constraints']['request_allergens'], ['peanut'])
        self.assertEqual(snap['constraints']['request_diet'], 'veg')
        order = self.place(self.preview(user=2)['confirmation_id'], user=2)
        self.assertEqual(order['snapshot']['constraints']['request_allergens'], ['peanut'])
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['constraints']['request_allergens'], [])

    def test_order_diet_migration_and_monotone_changes(self):
        from backend import accounts, recovery
        self.update(user=2, dish='d4')
        recovery.setup(self.db)
        with connect(self.db) as db:
            db.execute('DROP TABLE cart_order_diet')
            db.execute("DELETE FROM schema_migrations WHERE name='005_order_diet.sql'")
        accounts.migration(self.db)
        accounts.migration(self.db)
        result = commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None, None,
                                      ['milk'], None, False, request_diet='jain')
        self.assertEqual(result['constraints']['request_diet'], 'jain')
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None, None,
                                 [], None, False, request_diet='veg')
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d1')
        with connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM schema_migrations WHERE name='005_order_diet.sql'").fetchone()[0], 1)
        self.assertEqual(commerce.view(self.db, 2, self.fixtures)['constraints']['request_allergens'], ['milk'])

    def test_concurrent_order_restrictions_are_versioned(self):
        def narrow(allergen):
            try:
                return commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                    None, [allergen], None, False, expected_cart_version=0)
            except commerce.Rejected:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(narrow, ['milk','peanut']))
        self.assertEqual(sum(result is not None for result in results), 1)
        current = commerce.view(self.db, 2, self.fixtures)
        self.assertEqual(current['cart_version'], 1)
        self.assertIn(current['constraints']['request_allergens'], [['milk'], ['peanut']])
        self.assertEqual(current['items'], [])

    def test_request_diet_never_weakens_jain_profile(self):
        with connect(self.db) as db: db.execute("UPDATE users SET diet='jain' WHERE id=2")
        commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                             None, None, None, False, request_diet='veg')
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d1')
        self.assertEqual(self.update(user=2, dish='d4')['constraints']['request_diet'], 'veg')

    def test_eta_removal_requires_owned_current_review(self):
        commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                             None, ['peanut'], 30, False, request_diet='veg')
        review = proposals.create(self.db, 2, 'clear_eta', now=1000)['proposals'][0]
        self.assertEqual(review['review']['before']['constraints']['max_eta_minutes'], 30)
        self.assertIsNone(review['review']['snapshot']['constraints']['max_eta_minutes'])
        token = review['proposal_id']
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 1, token, now=1001)
        self.assertEqual(commerce.view(self.db, 2, self.fixtures)['constraints']['max_eta_minutes'], 30)
        applied = proposals.apply(self.db, 2, token, now=1001)
        self.assertIsNone(applied['constraints']['max_eta_minutes'])
        self.assertEqual(applied['constraints']['request_allergens'], ['peanut'])
        self.assertEqual(applied['constraints']['request_diet'], 'veg')
        self.assertEqual(applied['items'], [])
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, token, now=1001)

    def test_unverified_spice_persists_until_reviewed_removal(self):
        from backend import accounts, recovery
        commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                             None, ['peanut'], None, False, request_diet='veg', spice_required=True)
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d4')
        recovery.setup(self.db)
        accounts.migration(self.db)
        accounts.migration(self.db)
        commerce.setup(self.db, self.fixtures)  # repeat startup against the same database
        self.assertTrue(commerce.view(self.db, 2, self.fixtures)['constraints']['spice_required'])
        review = proposals.create(self.db, 2, 'clear_spice', now=1000)['proposals'][0]
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 1, review['proposal_id'], now=1001)
        applied = proposals.apply(self.db, 2, review['proposal_id'], now=1001)
        self.assertFalse(applied['constraints']['spice_required'])
        self.assertEqual(applied['constraints']['request_allergens'], ['peanut'])
        self.assertEqual(applied['constraints']['request_diet'], 'veg')
        self.assertEqual(self.update(user=2, dish='d4')['items'][0]['dish_id'], 'd4')
        with connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM schema_migrations WHERE name='006_order_spice.sql'").fetchone()[0], 1)

    def test_maximum_spice_does_not_resolve_an_unspecified_minimum(self):
        commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                             None, None, None, False, spice_required=True)
        result = commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                                      None, None, None, False, max_spice_level=3)
        self.assertTrue(result['constraints']['spice_required'])
        self.assertEqual(result['constraints']['max_spice_level'], 3)
        self.assertEqual(result['constraint_evidence']['spice']['status'], 'unknown')
        with self.assertRaises(commerce.Rejected):
            self.update(user=2, dish='d4')
        result = commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                                      None, None, None, False, min_spice_level=2)
        self.assertFalse(result['constraints']['spice_required'])
        self.assertEqual(result['constraints']['max_spice_level'], 3)

    def test_remove_order_only_restrictions_never_changes_profile(self):
        commerce.update_cart(self.db, 1, self.fixtures, '', 1, 'restrict', None, None,
                             ['peanut','milk'], None, False, request_diet='jain')
        review = proposals.create(self.db, 1, 'remove_allergen', target='peanuts', now=1000)['proposals'][0]
        self.assertIn('peanut', review['review']['before']['constraints']['request_allergens'])
        self.assertEqual(review['review']['snapshot']['constraints']['request_allergens'], ['milk'])
        self.assertEqual(review['review']['snapshot']['constraints']['profile_allergens'], ['peanut'])
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, review['proposal_id'], now=1001)
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 1, review['proposal_id'], now=1300)
        result = proposals.apply(self.db, 1, review['proposal_id'], now=1001)
        self.assertEqual(result['constraints']['request_allergens'], ['milk'])
        with self.assertRaises(commerce.Rejected): self.update(user=1, dish='d2')
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 1, review['proposal_id'], now=1001)
        diet = proposals.create(self.db, 1, 'clear_diet', now=1000)['proposals'][0]
        self.assertEqual(proposals.apply(self.db, 1, diet['proposal_id'], now=1001)['constraints']['diet'], 'veg')
        self.assertIsNone(commerce.view(self.db, 1, self.fixtures)['constraints']['request_diet'])

    def test_removal_is_version_bound_and_concurrent_once(self):
        commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None, None,
                             ['peanut'], None, False, request_diet='veg')
        stale = proposals.create(self.db, 2, 'clear_diet', now=1000)['proposals'][0]['proposal_id']
        self.update(user=2, dish='d4')
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, stale, now=1001)
        review = proposals.create(self.db, 2, 'remove_allergen', target='peanut', now=1000)['proposals'][0]['proposal_id']
        def apply(_):
            try: return proposals.apply(self.db, 2, review, now=1001)
            except commerce.Rejected: return None
        with ThreadPoolExecutor(max_workers=2) as pool: results = list(pool.map(apply, range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual([i['dish_id'] for i in commerce.view(self.db, 2, self.fixtures)['items']], ['d4'])

    def test_budget_and_request_restrictions_commit_together(self):
        version = commerce.view(self.db, 2, self.fixtures)['cart_version']
        change = {'budget_paise':30000, 'expected_cart_version':version}
        restriction = {'food_query':'paneer', 'requested_diet':'veg', 'request_allergens':['peanut'],
                       'max_eta_minutes':30, 'spice_required':True}
        review = proposals.create(self.db, 2, 'budgets', budget_change=change,
                                  order_restrictions=restriction, now=1000)['proposals'][0]
        before = commerce.view(self.db, 2, self.fixtures)['constraints']
        self.assertEqual(before['budget_paise'], 50000)
        self.assertEqual(before['request_allergens'], [])
        self.assertEqual(review['review']['snapshot']['constraints']['request_allergens'], ['peanut'])
        after = proposals.apply(self.db, 2, review['proposal_id'], now=1001)['constraints']
        self.assertEqual((after['budget_paise'], after['request_diet'], after['request_allergens'],
                          after['max_eta_minutes'], after['spice_required']), (30000, 'veg', ['peanut'], 30, True))

    def test_contract_recovery_delayed_commit_and_owner_isolation(self):
        import threading
        from hashlib import sha256
        from backend import contract_recovery
        bearer = 'synthetic-test-only'
        with connect(self.db) as db:
            db.execute('INSERT INTO tokens VALUES(?,?)', (sha256(bearer.encode()).hexdigest(),2))
        proposal = proposals.create(self.db, 2, 'budgets', budget_change={
            'budget_paise':30000, 'expected_cart_version':0}, order_restrictions={
            'food_query':'paneer', 'requested_diet':'veg', 'request_allergens':['peanut']})['proposals'][0]['proposal_id']
        contract_recovery.reserve(self.db, 2, proposal, bearer)
        self.assertEqual(contract_recovery.status(self.db, 2), 'UNKNOWN')
        self.assertEqual(contract_recovery.status(self.db, 1), 'NONE')
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d4')
        gate = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(lambda: (gate.wait(), proposals.apply(self.db, 2, proposal))[1])
            self.assertEqual(contract_recovery.status(self.db, 2), 'UNKNOWN')
            observed = commerce.view(self.db, 2, self.fixtures)
            self.assertEqual(observed['constraints']['request_allergens'], [])
            gate.set()
            applied = future.result(timeout=5)
        self.assertEqual(contract_recovery.status(self.db, 2), 'APPLIED')
        self.assertEqual((applied['constraints']['budget_paise'], applied['constraints']['request_allergens']),
                         (30000, ['peanut']))
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, proposal)
        self.assertEqual(commerce.view(self.db, 2, self.fixtures)['items'], [])

    def test_contract_recovery_expired_unapplied_is_read_only(self):
        from hashlib import sha256
        from backend import contract_recovery
        bearer = 'synthetic-test-only'
        with connect(self.db) as db:
            db.execute('INSERT INTO tokens VALUES(?,?)', (sha256(bearer.encode()).hexdigest(),2))
        token = proposals.create(self.db, 2, 'budgets', budget_change={'budget_paise':30000, 'expected_cart_version':0})['proposals'][0]['proposal_id']
        contract_recovery.reserve(self.db, 2, token, bearer)
        with connect(self.db) as db:
            db.execute('UPDATE contract_attempts SET expires_at=1 WHERE user_id=2')
            db.execute('UPDATE cart_proposals SET expires_at=1 WHERE user_id=2')
            before = db.execute('SELECT proposal_hash,expires_at,outcome FROM contract_attempts WHERE user_id=2').fetchone()
        self.assertEqual(contract_recovery.status(self.db, 2), 'NOT_APPLIED')
        with connect(self.db) as db:
            self.assertEqual(before, db.execute('SELECT proposal_hash,expires_at,outcome FROM contract_attempts WHERE user_id=2').fetchone())
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, token)
        self.assertEqual(commerce.view(self.db, 2, self.fixtures)['constraints']['budget_paise'], 50000)

    def test_remove_order_diet_preserves_stricter_profile(self):
        with connect(self.db) as db: db.execute("UPDATE users SET diet='jain' WHERE id=2")
        commerce.update_cart(self.db, 2, self.fixtures, '', 1, 'restrict', None,
                             None, None, None, False, request_diet='veg')
        review = proposals.create(self.db, 2, 'clear_diet', now=1000)['proposals'][0]
        after = proposals.apply(self.db, 2, review['proposal_id'], now=1001)
        self.assertEqual((after['constraints']['diet'], after['constraints']['request_diet']), ('jain', None))
        with self.assertRaises(commerce.Rejected): self.update(user=2, dish='d1')

    def test_definite_rejection_cannot_be_replayed(self):
        from hashlib import sha256
        from backend import contract_recovery
        bearer = 'synthetic-test-only'
        with connect(self.db) as db:
            db.execute('INSERT INTO tokens VALUES(?,?)', (sha256(bearer.encode()).hexdigest(),2))
        token = proposals.create(self.db, 2, 'budgets', budget_change={'budget_paise':30000, 'expected_cart_version':0})['proposals'][0]['proposal_id']
        contract_recovery.reserve(self.db, 2, token, bearer)
        self.assertEqual(contract_recovery.rejected(self.db, 2, token), 'REJECTED')
        self.assertEqual(contract_recovery.status(self.db, 2), 'REJECTED')
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, token)
        self.assertEqual(commerce.view(self.db, 2, self.fixtures)['constraints']['budget_paise'], 50000)

    def test_per_item_migration_upgrades_existing_database_and_repeats(self):
        from backend import accounts, recovery
        self.update(dish='d4')
        recovery.setup(self.db)
        with connect(self.db) as db:
            db.execute('DROP TABLE cart_item_limits')
            db.execute("DELETE FROM schema_migrations WHERE name='004_per_item_budget.sql'")
        accounts.migration(self.db)
        accounts.migration(self.db)
        with connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM schema_migrations WHERE name='004_per_item_budget.sql'").fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1 AND dish_id=?', ('d4',)).fetchone()[0], 1)
        self.assertIsNone(commerce.view(self.db, 1, self.fixtures)['constraints']['per_item_budget_paise'])

    def test_swap_rejects_budget_unavailability_and_missing_target(self):
        self.update(dish='d4', budget=20000)
        original = commerce.view(self.db,1,self.fixtures)
        with self.assertRaises(commerce.Rejected): self.update(dish='d1',op='replace',replace='d4')
        self.assertEqual(commerce.view(self.db,1,self.fixtures),original)
        self.fixtures[0]['dishes'][0]['available'] = False
        with self.assertRaises(commerce.Rejected): self.update(dish='d1',op='replace',replace='d4')
        with self.assertRaises(commerce.Rejected): self.update(dish='d1',op='replace',replace='missing')
        with self.assertRaises(commerce.Rejected): self.update(user=2,dish='d1',op='replace',replace='d4')
        self.assertEqual(commerce.view(self.db,1,self.fixtures),original)

    def test_preview_stale_expiry_and_ownership(self):
        with self.assertRaises(commerce.Rejected): self.preview()
        self.update()
        p = self.preview()['confirmation_id']
        with self.assertRaises(commerce.Rejected): self.place('forged')
        with self.assertRaises(commerce.Rejected): self.place(p,user=2)
        with self.assertRaises(commerce.Rejected): self.place(p,now=1300)
        self.update(quantity=2,op='set')
        with self.assertRaises(commerce.Rejected): self.place(p)
        p = self.preview()['confirmation_id']
        self.fixtures[0]['dishes'][3]['price_paise'] += 1
        with self.assertRaises(commerce.Rejected): self.place(p)
        self.fixtures[0]['dishes'][3]['price_paise'] -= 1
        self.fixtures[0]['dishes'][3]['available'] = False
        with self.assertRaises(commerce.Rejected): self.place(p)
        self.fixtures[0]['dishes'][3]['available'] = True
        self.fixtures[0]['open'] = False
        with self.assertRaises(commerce.Rejected): self.preview()
        with self.assertRaises(commerce.Rejected): self.place(p)
        self.fixtures[0]['open'] = True
        with connect(self.db) as db: db.execute("UPDATE users SET diet='jain' WHERE id=1")
        with self.assertRaises(commerce.Rejected): self.place(p)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items WHERE user_id=1').fetchone()[0],1)

    def test_high_value_and_concurrent_retry(self):
        for qty in (9,10,11):
            if qty == 9: self.update(user=3,quantity=qty)
            else: self.update(user=3,quantity=qty,op='set')
            preview = self.preview(user=3)
            self.assertEqual(preview['high_value_acknowledgement_required'], qty > 10)
        token = preview['confirmation_id']
        for ack in (None, 200000, 220001):
            with self.assertRaises(commerce.Rejected): self.place(token,user=3,ack=ack)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: commerce.place(self.db,3,self.fixtures,token,220000,1001), range(2)))
        self.assertEqual(len({r['order_id'] for r in results}),1)
        self.assertEqual(sorted(r['retry'] for r in results),[False,True])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        self.assertEqual(commerce.view(self.db,3,self.fixtures)['items'], [])
        self.fixtures[0]['dishes'][3]['price_paise'] = 1
        tracked = commerce.track(self.db,3,results[0]['order_id'],1002)
        self.assertEqual(tracked['snapshot']['total_paise'],220000)
        with self.assertRaises(commerce.Rejected): commerce.track(self.db,1,results[0]['order_id'],1002)
        self.assertEqual(commerce.track(self.db,3,results[0]['order_id'],1241)['state'],'DELIVERED')
        with self.assertRaises(commerce.Rejected): commerce.track(self.db,3,results[0]['order_id'],1061,True)


    def test_budget_boundaries_and_stale_high_value_acknowledgement(self):
        for quantity in (9, 10):
            self.update(user=3, quantity=quantity)
            preview = self.preview(user=3)
            self.assertFalse(preview['high_value_acknowledgement_required'])
            self.assertFalse(self.place(preview['confirmation_id'], user=3)['retry'])
        self.update(user=3, quantity=11)
        old = self.preview(user=3)['confirmation_id']
        self.update(user=3, quantity=12, op='set')
        with self.assertRaises(commerce.Rejected): self.place(old, user=3, ack=220000)
        self.update(user=3, quantity=1, op='set', budget=20000)
        with self.assertRaises(commerce.Rejected): self.update(user=3, quantity=2, op='set')
        self.assertEqual(commerce.view(self.db,3,self.fixtures)['total_paise'],20000)

    def test_simulator_and_cancel_race(self):
        self.update()
        order = self.place(self.preview()['confirmation_id'])['order_id']
        for elapsed, state in [(0,'PLACED'),(60,'ACCEPTED'),(120,'PREPARING'),(180,'OUT_FOR_DELIVERY'),(240,'DELIVERED')]:
            self.assertEqual(commerce.track(self.db,1,order,1001+elapsed)['state'],state)
        def attempt(_):
            try:
                return commerce.track(self.db,1,order,1010,True)['state']
            except commerce.Rejected:
                return 'REJECTED'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), ['CANCELLED','REJECTED'])
        self.assertEqual(commerce.track(self.db,1,order,2000)['state'],'CANCELLED')

    def test_cancel_is_persistent_and_only_while_placed(self):
        self.update()
        token = self.preview()['confirmation_id']
        order = self.place(token)['order_id']
        self.assertEqual(commerce.track(self.db,1,order,1010,True)['state'],'CANCELLED')
        self.assertEqual(commerce.track(self.db,1,order,1500)['state'],'CANCELLED')
        with self.assertRaises(commerce.Rejected): commerce.track(self.db,1,order,1500,True)

    def test_proposal_expiry_ownership_stale_state_and_concurrency(self):
        def new():
            return proposals.create(self.db, 1, 'basket', [['d1'], ['d4']], now=1000)['proposals'][0]['proposal_id']

        token = new()
        with self.assertRaises(commerce.Rejected):
            proposals.apply(self.db, 2, token, now=1001)
        with self.assertRaises(commerce.Rejected):
            proposals.apply(self.db, 1, 'forged', now=1001)
        with self.assertRaises(commerce.Rejected):
            proposals.apply(self.db, 1, token, now=1300)
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'], [])

        for mutation in ('profile', 'price', 'availability', 'closed'):
            token = new()
            if mutation == 'profile':
                with connect(self.db) as db:
                    db.execute("UPDATE users SET allergens=? WHERE id=1", ('["peanut","milk"]',))
            else:
                modified = copy.deepcopy(self.fixtures)
                if mutation == 'price':
                    modified[0]['dishes'][0]['price_paise'] += 1
                elif mutation == 'availability':
                    modified[0]['dishes'][0]['available'] = False
                else:
                    modified[0]['open'] = False
                with connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(modified),))
            with self.assertRaises(commerce.Rejected):
                proposals.apply(self.db, 1, token, now=1001)
            with connect(self.db) as db:
                db.execute("UPDATE users SET allergens=? WHERE id=1", ('["peanut"]',))
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (json.dumps(self.fixtures),))
            self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'], [])

        token = new()
        def attempt(_):
            try:
                proposals.apply(self.db, 1, token, now=1001)
                return 'OK'
            except commerce.Rejected:
                return 'REJECTED'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), ['OK','REJECTED'])
        cart = commerce.view(self.db, 1, self.fixtures)
        self.assertEqual([(item['dish_id'], item['quantity']) for item in cart['items']], [('d1',1),('d4',1)])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0], 0)

    def test_budget_review_concurrent_application_and_expiry(self):
        change = {'budget_paise':45000, 'per_item_budget_paise':20000,
                  'clear_per_item_budget':False, 'expected_cart_version':0}
        token = proposals.create(self.db, 1, 'budgets', now=1000, budget_change=change)['proposals'][0]['proposal_id']
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 2, token, now=1001)
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db, 1, token, now=1300)
        def attempt(_):
            try:
                proposals.apply(self.db, 1, token, now=1001)
                return 'OK'
            except commerce.Rejected:
                return 'REJECTED'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), ['OK','REJECTED'])
        cart = commerce.view(self.db, 1, self.fixtures)
        self.assertEqual((cart['constraints']['budget_paise'], cart['constraints']['per_item_budget_paise'],
                          cart['cart_version'], cart['items']), (45000, 20000, 1, []))
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0], 0)

    def test_scoped_proposal_invalid_after_new_turn_or_process_restart(self):
        from unittest.mock import patch
        scope = proposals.advance_scope(self.db, 1, 'synthetic-session')
        token = proposals.create(self.db, 1, 'basket', [['d4']], now=1000, scope=scope)['proposals'][0]['proposal_id']
        proposals.advance_scope(self.db, 1, 'synthetic-session')
        with self.assertRaisesRegex(commerce.Rejected, 'Conversation changed'):
            proposals.apply(self.db, 1, token, now=1001)
        token = proposals.create(self.db, 1, 'basket', [['d4']], now=1000, scope=scope)['proposals'][0]['proposal_id']
        with patch.object(proposals, 'PROCESS_ID', 'new-process'):
            with self.assertRaisesRegex(commerce.Rejected, 'Conversation changed'):
                proposals.apply(self.db, 1, token, now=1001)
        self.assertEqual(commerce.view(self.db, 1, self.fixtures)['items'], [])

if __name__ == '__main__': unittest.main()
