"""Explicit favorites rank only verified, owner-scoped catalog candidates."""
import json
import time
import unittest
from contextlib import closing
from backend import customer_preferences as prefs, recommendation_assurance as assurance
from backend.dev_api import connect
from backend.tests import test_customer_preferences as fixture


class FavoritePreferenceTests(unittest.TestCase):
    def setUp(self):
        fixture.PreferencesTest.setUp(self)
        # A previously unseen city, venue and dish identities; production code
        # receives them through the normal catalog and never knows these names.
        with closing(connect(self.db)) as db,db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            venue=catalog[0];venue['id']='harbour-restaurant-97';venue['city']='Cedarford';venue['cuisine']='Coastal';venue['name']='Riverstone Kitchen'
            for index,dish in enumerate(venue['dishes']):dish['id']=f'unfamiliar-dish-{index}'
            self.ids=[dish['id'] for dish in venue['dishes']]
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            db.execute("UPDATE users SET city='Cedarford' WHERE id IN (1,2)")

    def tearDown(self): fixture.PreferencesTest.tearDown(self)

    def candidates(self,uid):
        rows={'restaurants':[{'id':'harbour-restaurant-97','matching_dishes':[{'id':x} for x in self.ids[:4]]}]}
        session={'uid':uid};ref=assurance.issue(self.db,session,rows,now=time.time())
        return assurance.verify(self.db,session,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']})['candidates']

    def test_rank_update_preservation_and_owner_isolation(self):
        initial=self.candidates(1)
        target=initial[1]['candidate_id']
        saved=prefs.save(self.db,1,{'expected_revision':0,'enabled':True,'favorite_dish_ids':[target]})
        self.assertEqual(saved['favorite_dish_ids'],[target]);self.assertEqual(prefs.read(self.db,2)['favorite_dish_ids'],[])
        ranked=self.candidates(1)
        self.assertEqual(ranked[0]['candidate_id'],target)
        self.assertEqual({x['candidate_id']:x['status'] for x in initial},{x['candidate_id']:x['status'] for x in ranked})
        updated=prefs.save(self.db,1,{'expected_revision':1,'enabled':True,'cuisines':['Coastal']})
        self.assertEqual(updated['favorite_dish_ids'],[target])
        cleared=prefs.save(self.db,1,{'expected_revision':2,'enabled':True,'favorite_dish_ids':[]})
        self.assertEqual(cleared['favorite_dish_ids'],[])
        with self.assertRaises(prefs.PreferenceConflict):prefs.save(self.db,1,{'expected_revision':2,'enabled':True})

    def test_disabled_or_deleted_favorites_do_not_rank(self):
        baseline=self.candidates(1);target=baseline[1]['candidate_id']
        prefs.save(self.db,1,{'expected_revision':0,'enabled':False,'favorite_dish_ids':[target]})
        self.assertEqual([x['candidate_id'] for x in self.candidates(1)],[x['candidate_id'] for x in baseline])
        self.assertEqual(prefs.delete(self.db,1,1)['favorite_dish_ids'],[])

    def test_favorites_cannot_override_diet_or_allergens(self):
        # User 2 is Jain with a peanut exclusion. Choose one catalog dish the
        # independent verifier has already rejected under these restrictions.
        rows=self.candidates(2);bad=next(row for row in rows if row['status']!='VERIFIED')
        prefs.save(self.db,2,{'expected_revision':0,'enabled':True,'favorite_dish_ids':[bad['candidate_id']]})
        after=self.candidates(2)
        self.assertEqual(next(row['status'] for row in after if row['candidate_id']==bad['candidate_id']),bad['status'])
        self.assertEqual(after[0]['status'],'VERIFIED')

if __name__=='__main__':unittest.main()
