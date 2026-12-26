"""Small exhaustive reference for multi-restaurant disruption repair."""
import copy
import itertools
import json
import unittest
from backend import collaborative_groups as groups, group_allocation
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture


class MultiRestaurantRepairOracleTest(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            for rid,did,price in (('r2','d6',20000),('r3','d7',19500)):
                restaurant=copy.deepcopy(catalog[0]);restaurant['id']=rid;restaurant['name']='Synthetic venue '+rid
                restaurant['dishes']=[copy.deepcopy(next(d for d in restaurant['dishes'] if d['id']=='d4'))]
                restaurant['dishes'][0].update(id=did,price_paise=price);catalog.append(restaurant)
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(catalog),))
        state=groups.inspect(self.db,1,self.gid)
        groups.set_budget(self.db,1,self.gid,state['revision'],100000,shared=True)
        state=groups.inspect(self.db,1,self.gid)
        groups.set_restaurant_policy(self.db,1,self.gid,state['revision'],True)
        self.ids={}
        for uid,dish,locked in ((1,'d4',True),(2,'d6',False),(3,'d7',True)):
            state=groups.inspect(self.db,uid,self.gid);self.ids[uid]=state['member_id']
            groups.select(self.db,uid,self.gid,state['revision'],state['selection_revision'],
                          [{'dish_id':dish,'quantity':1,'locked':locked}])
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(r for r in catalog if r['id']=='r2')['open']=False
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(catalog),))

    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)

    def test_matches_exhaustive_reference_and_preserves_locked_restaurants(self):
        state=groups.inspect(self.db,1,self.gid)
        slots=[{'member_id':self.ids[1],'quantity':1,'candidates':['d4','d1']},
               {'member_id':self.ids[2],'quantity':1,'candidates':['d6','d4','d7']},
               {'member_id':self.ids[3],'quantity':1,'candidates':['d7','d4']}]
        result=group_allocation.repair(self.db,1,self.gid,state['revision'],slots,max_combinations=100)
        self.assertEqual(result['status'],'FEASIBLE');self.assertEqual(result['independent_verification'],'VERIFIED')
        # Independently enumerate this known synthetic domain: d6 is closed;
        # d4 and d7 are safe, prices are explicit, and host/participant 3 locks
        # are mandatory. No solver or application feasibility flag is reused.
        prices={'d4':20000,'d7':19500};old=('d4','d6','d7');valid=[]
        for choice in itertools.product(*(slot['candidates'] for slot in slots)):
            if choice[0]!='d4' or choice[2]!='d7' or any(dish not in prices for dish in choice):continue
            subtotal=sum(prices[dish] for dish in choice)
            if subtotal>100000 or any(prices[dish]>50000 for dish in choice):continue
            valid.append((sum(a!=b for a,b in zip(choice,old)),subtotal,choice))
        chosen=tuple(item['dish_id'] for item in result['assignments'])
        self.assertTrue(valid)
        # Similarity is ranked before subtotal by the existing repair policy;
        # this oracle checks only its independently enumerable first objective.
        self.assertEqual(sum(a!=b for a,b in zip(chosen,old)),min(x[0] for x in valid))
        self.assertIn((sum(a!=b for a,b in zip(chosen,old)),result['subtotal_paise'],chosen),valid)
        self.assertEqual(chosen[0],'d4');self.assertEqual(chosen[2],'d7')
        self.assertTrue(result['solver_contract']['search_complete'])
        self.assertTrue(result['repair_review']['minimum_change_proven'])
