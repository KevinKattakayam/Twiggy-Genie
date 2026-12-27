"""Compound reviews use one authoritative snapshot and one atomic proposal."""
import copy
import json
import unittest
from backend import commerce, compound_cart, proposals
from backend.dev_api import connect
from backend.tests.test_targeted_repair_v20 import TargetedRepairTest


class CompoundCartTest(unittest.TestCase):
    setUp=TargetedRepairTest.setUp
    tearDown=TargetedRepairTest.tearDown

    def review(self,text):
        intent=compound_cart.extract(text)
        self.assertIsNotNone(intent)
        return proposals.create(self.db,1,'compound_cart',compound_operations=[op.model_dump() for op in intent.operations],
            compound_requirements=intent.requirements.model_dump() if intent.requirements else None)['proposals'][0]

    def test_atomic_set_and_replace_preserves_unaffected(self):
        before=commerce.view(self.db,1,self.catalog)
        proposal=self.review('set Menu fern to two and replace Menu sun with Menu cloud')
        review=proposal['review']
        self.assertEqual(commerce.view(self.db,1,self.catalog),before)
        self.assertEqual({i['dish_id']:i['quantity'] for i in review['before']['items']},{'sun':1,'fern':1})
        self.assertEqual({i['dish_id']:i['quantity'] for i in review['snapshot']['items']},{'cloud':1,'fern':2})
        self.assertEqual(review['verification']['status'],'VERIFIED')
        after=proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in after['items']},{'cloud':1,'fern':2})
        self.assertEqual(after['constraints'],before['constraints'])
        with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,proposal['proposal_id'])

    def test_mixed_negation_blocks_conflicting_targets_without_partial_changes(self):
        before=commerce.view(self.db,1,self.catalog)
        with self.assertRaisesRegex(commerce.Rejected,'changes and protects'):
            self.review('remove Menu sun and add one Menu cloud but do not remove Menu sun')
        with self.assertRaisesRegex(commerce.Rejected,'replacement would change'):
            self.review('replace Menu sun with Menu cloud and do not add Menu cloud')
        self.assertEqual(commerce.view(self.db,1,self.catalog),before)
        draft=self.review('add one Menu cloud but do not remove Menu sun')
        applied=proposals.apply(self.db,1,draft['proposal_id'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in applied['items']},
                         {'sun':1,'fern':1,'cloud':1})

    def test_catalog_revision_and_ambiguous_names_reject_without_changes(self):
        proposal=self.review('add two Menu cloud and remove Menu sun')
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            catalog[0]['dishes'][0]['price_paise']+=1
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(catalog),))
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(self.db,1,self.catalog)['items']},{'sun':1,'fern':1})
        with connect(self.db) as db:
            catalog[0]['dishes'][3]['name']=catalog[0]['dishes'][1]['name']
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(catalog),))
        with self.assertRaises(commerce.Rejected):self.review('add two Menu fern and remove Menu sun')

    def test_profile_restrictions_and_unknown_extra_requirements_are_not_relaxed(self):
        with self.assertRaises(commerce.Rejected):self.review('add one Menu hazard and remove Menu sun')
        self.assertIsNone(compound_cart.extract('add one Menu cloud and remove Menu sun without sesame'))
        self.assertEqual({i['dish_id']:i['quantity'] for i in commerce.view(self.db,1,self.catalog)['items']},{'sun':1,'fern':1})

    def test_same_named_dish_in_another_city_does_not_create_local_ambiguity(self):
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            catalog[0]['city']='Rivérhaven'
            elsewhere=copy.deepcopy(catalog[0])
            elsewhere.update(id='other-venue',city='Farwater')
            elsewhere['dishes']=[copy.deepcopy(next(dish for dish in catalog[0]['dishes'] if dish['id']=='cloud'))]
            elsewhere['dishes'][0]['id']='other-cloud'
            catalog.append(elsewhere)
            db.execute('UPDATE users SET city=? WHERE id=1',('Rive\u0301rhaven',))
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(catalog),))
        proposal=self.review('add one Menu cloud and remove Menu sun')
        self.assertEqual({i['dish_id']:i['quantity'] for i in proposal['review']['snapshot']['items']},{'cloud':1,'fern':1})
        applied=proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in applied['items']},{'cloud':1,'fern':1})

    def test_compound_restrictions_and_cart_are_reviewed_and_committed_together(self):
        before=commerce.view(self.db,1,self.catalog)
        proposal=self.review('set Menu fern to two and remove Menu sun and avoid sesame and spice level at most 3 and budget under ₹500 total')
        reviewed=proposal['review']['snapshot']
        self.assertEqual(commerce.view(self.db,1,self.catalog),before)
        self.assertEqual((reviewed['constraints']['request_allergens'],reviewed['constraints']['max_spice_level'],reviewed['constraints']['budget_paise']),(['sesame'],3,49999))
        final=proposals.apply(self.db,1,proposal['proposal_id'])
        self.assertEqual(final['constraints'],reviewed['constraints'])
        self.assertEqual({i['dish_id']:i['quantity'] for i in final['items']},{'fern':2})
        self.assertEqual(final['constraints']['profile_allergens'],['peanut'])
        # A larger requested ceiling must not relax an existing lower limit.
        proposal=self.review('add one Menu fern and budget under ₹800 total')
        self.assertEqual(proposal['review']['snapshot']['constraints']['budget_paise'],49999)


if __name__=='__main__': unittest.main()
