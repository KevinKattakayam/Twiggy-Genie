import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from backend.catalog import mapped_records, parse_csv_pair, validate_canonical
from backend.policy import catalog_facts, evaluate
from backend import commerce
from backend.dev_api import initialize, connect
from tools.import_organizer import audit_and_map

ROOT = Path(__file__).parents[2]


class CatalogBoundaryTest(unittest.TestCase):
    def test_import_prices_require_exact_integral_paise(self):
        mapping = {'price_unit':'rupees', 'entities':{
            'restaurant':{'id':'id','name':'name','city':'city','cuisine':'cuisine','open':'open'},
            'dish':{'id':'id','restaurant_id':'restaurant_id','name':'name','kind':'kind',
                    'price_paise':'price','allergens':'allergens','available':'available'}}}
        prices = ['1.01', '2.005', '0.000000000000000000000000000001', 'NaN', True, '3.50']
        records = {'restaurants':[{'id':'v','name':'Venue','city':'Town','cuisine':'Food','open':True}],
                   'dishes':[{'id':str(i),'restaurant_id':'v','name':'Dish','kind':'veg',
                              'price':price,'allergens':[],'available':True} for i,price in enumerate(prices)]}
        result, audit = validate_canonical(mapped_records(records,mapping),source='independent-test')
        self.assertEqual([(dish['id'],dish['price_paise']) for dish in result['restaurants'][0]['dishes']],
                         [('0',101),('5',350)])
        self.assertEqual(audit['rejected']['dish_price_invalid'],4)
        mapping['price_unit'] = 'unknown'
        with self.assertRaises(ValueError): mapped_records(records,mapping)

    def test_independent_schema_maps_to_canonical_and_keeps_unknowns(self):
        base = ROOT / 'data/fixtures/independent_catalog'
        records = {'restaurants':json.loads((base/'restaurants.json').read_text()),
                   'dishes':json.loads((base/'dishes.json').read_text())}
        mapping = json.loads((base/'mapping.json').read_text())
        canonical = mapped_records(records, mapping)
        result, audit = validate_canonical(canonical, source='independent-synthetic-v1', availability_policy='strict')
        self.assertEqual(audit['restaurants_accepted'], 3)
        self.assertEqual(audit['dishes_accepted'], 10)
        self.assertEqual([r['city'] for r in result['restaurants']], ['Mysuru','Jaipur','Mysuru'])
        dishes = {d['id']:d for r in result['restaurants'] for d in r['dishes']}
        self.assertEqual(dishes['ck-100']['price_paise'], 18000)
        self.assertIsNone(dishes['ck-101']['allergens'])
        self.assertIsNone(dishes['nl-201']['spice_level'])
        self.assertIsNone(dishes['nl-202']['spice_level'])
        self.assertFalse(dishes['ck-102']['available'])
        self.assertIsNone(result['restaurants'][1]['latitude'])
        self.assertFalse(result['restaurants'][2]['open'])
        verdict = evaluate('veg', frozenset({'peanut'}), catalog_facts(dishes['ck-101']))
        self.assertFalse(verdict.allowed)
        self.assertIn('ALLERGEN_DATA_UNKNOWN', verdict.reasons)
        contradiction = evaluate('veg', frozenset(), catalog_facts(dishes['nl-202']))
        self.assertFalse(contradiction.allowed)
        self.assertIn('DISH_METADATA_CONTRADICTORY', contradiction.reasons)

    def test_organizer_adapter_still_emits_same_canonical_contract(self):
        source = {'restaurants.json':[{'id':'R','name':'Cafe','city':'X','cuisine':'Fusion','rating':4.1,
                  'lat':None,'lng':None,'is_open':True}], 'dishes.json':[{'id':'D','restaurant_id':'R',
                  'name':'Rice','veg_type':'veg','price':123,'allergens':None,'jain_friendly':None,
                  'spice_level':None,'prep_minutes':None}], 'intents.json':[]}
        result, _ = audit_and_map(source, 'strict')
        dish = result['restaurants'][0]['dishes'][0]
        self.assertEqual((dish['id'],dish['kind'],dish['price_paise']),('D','veg',12300))
        self.assertIsNone(dish['allergens'])
        self.assertIsNone(dish['available'])

    def test_invalid_ids_and_unknown_restaurant_are_not_silently_accepted(self):
        canonical = [{'id':'r','name':'R','city':'X','cuisine':'Food','open':True,'dishes':[
            {'id':'d','restaurant_id':'missing','name':'Meal','kind':'veg','price_paise':100,
             'allergens':[],'available':True}]}]
        _, audit = validate_canonical(canonical, source='fixture')
        self.assertEqual(audit['dishes_accepted'],0)
        self.assertEqual(audit['rejected']['dish_unknown_restaurant'],1)

    def test_independently_named_csv_columns_use_the_same_mapping_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base/'venues.csv').write_text('venue,name,place,style,open\nv1,Test Bowl,Reykjavik,Meals,true\n')
            (base/'menu.csv').write_text('sku,venue,title,food,price,allergy,stock\nd1,v1,Bean Plate,plant,99,,yes\n')
            records = parse_csv_pair(base/'venues.csv', base/'menu.csv')
        mapping = {'price_unit':'rupees','entities':{
            'restaurant':{'id':'venue','name':'name','city':'place','cuisine':'style',
                          'open':{'field':'open','values':{'true':True,'false':False}}},
            'dish':{'id':'sku','restaurant_id':'venue','name':'title',
                    'kind':{'field':'food','values':{'plant':'veg'}},
                    'price_paise':'price','allergens':'allergy',
                    'available':{'field':'stock','values':{'yes':True,'no':False}}}}}
        result, audit = validate_canonical(mapped_records(records, mapping), source='csv-test')
        self.assertEqual(audit['cities'], {'Reykjavik':1})
        self.assertEqual(result['restaurants'][0]['dishes'][0]['price_paise'],9900)

    def test_missing_and_invalid_status_values_remain_fail_closed(self):
        canonical = [{'id':'r','name':'R','city':'X','cuisine':'Food','open':True,'open_hours':'bad','dishes':[
            {'id':'d','restaurant_id':'r','name':'Meal','kind':'plant','price_paise':100,
             'allergens':[],'available':'yes','spice_level':9}]}]
        result, audit = validate_canonical(canonical, source='edge-fixture')
        dish = result['restaurants'][0]['dishes'][0]
        self.assertEqual(dish['kind'],'unknown')
        self.assertIsNone(dish['available'])
        self.assertEqual(dish['availability_source'],'unknown')
        self.assertIsNone(dish['spice_level'])
        self.assertIsNone(result['restaurants'][0]['open_hours'])
        self.assertIn('dish_availability_invalid',audit['issues'])
        self.assertIn('dish_kind_invalid',audit['issues'])

    def test_catalog_source_metadata_does_not_change_payload_or_state_fingerprint(self):
        with tempfile.TemporaryDirectory() as folder:
            db_path = str(Path(folder)/'legacy.sqlite3')
            initialize(db_path)
            source_data = [{'id':'r','name':'R','city':'X','cuisine':'Food','open':True,'dishes':[
                {'id':'d','name':'Meal','kind':'veg','price_paise':100,'allergens':[],
                 'available':True,'availability_source':'simulated-listed'}]}]
            with connect(db_path) as db:
                db.execute('CREATE TABLE development_catalog (id INTEGER PRIMARY KEY, restaurants TEXT NOT NULL)')
                db.execute('INSERT INTO development_catalog VALUES(1,?)',(json.dumps(source_data),))
            commerce.setup(db_path, source_data, source='organizer-v1')
            with connect(db_path) as db:
                stored = json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
                source = db.execute('SELECT source FROM development_catalog').fetchone()[0]
            self.assertNotIn('catalog_source',stored[0])
            self.assertEqual(source,'organizer-v1')
            with closing(connect(db_path)) as db:
                self.assertEqual(commerce.catalog(db)[0]['catalog_source'],'organizer-v1')


if __name__ == '__main__':
    unittest.main()
