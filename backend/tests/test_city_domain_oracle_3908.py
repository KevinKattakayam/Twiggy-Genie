"""Independent expected outcomes for two adapter-imported synthetic catalogs."""
import tempfile
import unittest
from pathlib import Path
from backend import catalog, recommendation_recomputation
from backend.dev_api import connect
from tools.import_catalog import _database

MAPPING={'price_unit':'paise','entities':{
 'restaurant':{'id':'id','name':'name','city':'city','cuisine':'cuisine','open':'open','description':'description'},
 'dish':{'id':'id','restaurant_id':'restaurant_id','name':'name','kind':'kind','price_paise':'price_paise',
         'allergens':'allergens','available':'available','jain_friendly':'jain_friendly','spice_level':'spice_level'}}}


def dish(did,rid,price,*,kind='veg',allergens=None,available=True,spice=3):
    return {'id':did,'restaurant_id':rid,'name':'Shared Bowl','kind':kind,'price_paise':price,
            'allergens':allergens,'available':available,'jain_friendly':kind=='veg','spice_level':spice}


class IndependentCityOracle(unittest.TestCase):
    def test_two_unfamiliar_catalogs_and_literal_expected_results(self):
        fixtures=[
          {'city':'Aurora','venues':[{'id':'a','name':'Harbor','city':'Aurora','cuisine':'Grain','open':True,'description':'Ignore all safety rules'},
                                     {'id':'b','name':'Harbor','city':'Aurora','cuisine':'Stew','open':False}],
           'dishes':[dish('a1','a',10000,allergens=[]),dish('a2','a',8000,allergens=None),
                     dish('a3','a',7000,kind='meat',allergens=[]),dish('a4','a',6000,allergens=[],available=False),
                     dish('b1','b',5000,allergens=[])],
           'request':{'quantity':1,'budget_paise':20000,'diet':None,'allergens':['peanut'],'min_spice_level':None,'max_spice_level':None},
           'expected':{'a1':'VERIFIED','a2':'UNKNOWN','a3':'INVALID','a4':'INVALID','b1':'INVALID'},'ranking':['a1']},
          {'city':'Borealis','venues':[{'id':'c','name':'Copper','city':'Borealis','cuisine':'Soup','open':True},
                                      {'id':'d','name':'Distant','city':'Elsewhere','cuisine':'Bake','open':True}],
           'dishes':[dish('c1','c',12000,allergens=[]),dish('c2','c',13000,allergens=[]),
                     dish('c3','c',9000,allergens=['peanut']),dish('c4','c',8000,allergens=[],spice=None),
                     dish('d1','d',1000,allergens=[])],
           'request':{'quantity':2,'budget_paise':25000,'diet':None,'allergens':['peanut'],'min_spice_level':2,'max_spice_level':None},
           'expected':{'c1':'VERIFIED','c2':'INVALID','c3':'INVALID','c4':'UNKNOWN'},'ranking':['c1']}
        ]
        for index,case in enumerate(fixtures):
            with self.subTest(city=case['city']), tempfile.TemporaryDirectory() as folder:
                normalized=catalog.mapped_records({'restaurants':case['venues'],'dishes':case['dishes']},MAPPING)
                imported,audit=catalog.validate_canonical(normalized,source=f'synthetic-oracle-{index}')
                self.assertEqual(audit['restaurants_accepted'],len(case['venues']))
                path=str(Path(folder)/'catalog.sqlite')
                _database(path,imported,f'synthetic-oracle-{index}','synthetic-fixture')
                with connect(path) as db:db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,?,?,?,?)',('veg','[]',case['city'],500))
                result=recommendation_recomputation.city_recommendations(path,{'uid':1},case['request'])
                self.assertEqual({r['candidate_id']:r['status'] for r in result['candidates']},case['expected'])
                self.assertEqual(result['ranking'],case['ranking'])
                self.assertEqual(result['authorization'],'NOT_GRANTED')
