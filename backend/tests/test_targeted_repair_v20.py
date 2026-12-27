import copy,json,tempfile,unittest
from pathlib import Path
from backend import commerce,proposals
from backend.dev_api import connect,initialize
from backend.tests.test_commerce import FIXTURE

class TargetedRepairTest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.db=str(Path(self.tmp.name)/'db.sqlite');initialize(self.db)
  with connect(self.db) as db:
   db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
   db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','["peanut"]','Riverhaven',900),(2,'veg','[]','Riverhaven',900)])
  self.catalog=copy.deepcopy(FIXTURE);self.catalog[0].update(id='orchard-kitchen',name='Orchard',city='Riverhaven',cuisine='Local')
  for dish,key,price,spice,allergens in zip(self.catalog[0]['dishes'],['sun','fern','hazard','cloud','other'],[25000,10000,12000,15000,18000],[4,1,1,2,0],[[],[],['peanut'],[],[]]):
   dish.update(id=key,name='Menu '+key,kind='veg',jain_friendly=True,allergens=allergens,price_paise=price,spice_level=spice,available=True)
  commerce.setup(self.db,self.catalog)
  for dish in ('sun','fern'):commerce.update_cart(self.db,1,self.catalog,dish,1,'add',None,None,None,None,False)
 def tearDown(self):self.tmp.cleanup()
 def review(self,**filters):return proposals.create(self.db,1,'targeted_repair',target='sun',targeted_filters=filters)
 def test_preserves_unrelated_items_and_rechecks_constraints(self):
  result=self.review(lower_price=True,lower_spice=True,cuisine='Local');choices={x['review']['targeted_replacement']['candidate_dish_id']:x for x in result['proposals']}
  self.assertIn('cloud',choices);self.assertNotIn('hazard',choices);self.assertNotIn('other',choices)
  self.assertEqual({x['dish_id'] for x in commerce.view(self.db,1,self.catalog)['items']},{'sun','fern'})
  proposal=choices['cloud'];self.assertEqual(proposal['review']['verification']['status'],'VERIFIED');self.assertEqual(proposal['review']['snapshot']['total_paise'],25000)
  after=proposals.apply(self.db,1,proposal['proposal_id']);self.assertEqual({x['dish_id']:x['quantity'] for x in after['items']},{'cloud':1,'fern':1})
  with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal['proposal_id'])
 def test_stale_and_cross_owner_rejected(self):
  proposal=self.review(lower_price=True)['proposals'][0]
  with self.assertRaises(commerce.Rejected):proposals.apply(self.db,2,proposal['proposal_id'])
  with connect(self.db) as db:
   current=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);current[0]['dishes'][0]['price_paise']+=1;db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(current),))
  with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal['proposal_id'])
 def test_unknown_spice_stays_unknown(self):
  with connect(self.db) as db:
   current=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]);current[0]['dishes'][0]['spice_level']=0;db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(current),))
  result=self.review(lower_spice=True);self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['proposals'],[])
 def test_candidate_limit_is_bounded_and_never_claims_complete_search(self):
  from unittest.mock import patch
  with patch.dict('os.environ',{'TWIGGY_TARGETED_REPAIR_CANDIDATES':'1'}):
   self.assertFalse(self.review(lower_price=True)['search_complete'])
  with patch.dict('os.environ',{'TWIGGY_TARGETED_REPAIR_CANDIDATES':'1001'}):
   with self.assertRaises(commerce.Rejected):self.review(lower_price=True)
 def test_equivalent_unicode_city_and_cuisine_are_matched(self):
  with connect(self.db) as db:
   catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
   catalog[0].update(city='Rivérhaven',cuisine='Café local')
   db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(commerce.canonical(catalog),))
   db.execute('UPDATE users SET city=? WHERE id=1',('Rive\u0301rhaven',))
  result=self.review(lower_price=True,cuisine='Cafe\u0301 local')
  self.assertIn('cloud',{p['review']['targeted_replacement']['candidate_dish_id'] for p in result['proposals']})
if __name__=='__main__':unittest.main()
