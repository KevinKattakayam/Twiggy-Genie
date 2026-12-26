"""Independent tiny-domain oracle; deliberately limited to documented cases."""
import unittest
from backend import allocation_verifier


def oracle(restaurant,dish,quantity,budget,diet,excluded,min_spice):
    invalid=[]; unknown=[]
    if restaurant is None or dish is None:
        return 'UNKNOWN',None
    if not restaurant['open'] or not dish['available']: invalid.append('availability')
    if type(quantity) is not int or not 1<=quantity<=20: invalid.append('quantity')
    price=dish['price_paise']; total=price*quantity
    if total>budget: invalid.append('budget')
    if diet=='veg' and dish['kind']!='veg': invalid.append('diet')
    if excluded:
        if dish['allergens'] is None: unknown.append('allergens')
        elif set(excluded)&set(dish['allergens']): invalid.append('allergens')
    if min_spice is not None:
        if dish['spice_level'] is None: unknown.append('spice')
        elif dish['spice_level']<min_spice: invalid.append('spice')
    return ('INVALID' if invalid else 'UNKNOWN' if unknown else 'VERIFIED'),total


class BoundedDomainOracleTest(unittest.TestCase):
    def test_fixture_status_and_subtotal_against_independent_oracle(self):
        base={'id':'a','name':'Fixture','kind':'veg','jain_friendly':True,'allergens':[],
              'price_paise':100,'available':True,'spice_level':3,'prep_minutes':10}
        cases=[({},True,1,300,'veg',[],None),({'available':False},True,1,300,'veg',[],None),
               ({},False,1,300,'veg',[],None),({},True,2,150,'veg',[],None),
               ({'kind':'meat'},True,1,300,'veg',[],None),({'allergens':['peanut']},True,1,300,'veg',['peanut'],None),
               ({'allergens':None},True,1,300,'veg',['peanut'],None),({'spice_level':None},True,1,300,'veg',[],2),
               ({'spice_level':1},True,1,300,'veg',[],2),({},True,2,300,'veg',[],2)]
        for overrides,opened,quantity,budget,diet,excluded,min_spice in cases:
            dish={**base,**overrides};restaurant={'id':'r','city':'X','open':opened,'dishes':[dish]}
            user={'diet':diet,'allergens':excluded,'city':'X','budget':100,'latitude':None,'longitude':None}
            conf={'request_allergens':[],'request_diet':None,'budget_paise':budget,'per_item_budget_paise':None,
                  'spice_required':False,'min_spice_level':min_spice,'max_spice_level':None,'max_eta_minutes':None}
            with self.subTest(overrides=overrides,opened=opened,quantity=quantity,budget=budget,excluded=excluded,min_spice=min_spice):
                expected=oracle(restaurant,dish,quantity,budget,diet,excluded,min_spice)
                result=allocation_verifier.verify(user,conf,[restaurant],[{'quantity':quantity,'requirements':{}}],['a'])
                self.assertEqual((result['status'],result['subtotal_paise']),expected)


class RankingOracleTest(unittest.TestCase):
    def test_three_candidate_price_ranking_and_ties(self):
        # Fixture values and sort rule are specified independently of production.
        from backend.tests import test_recommendation_assurance as fixture_module
        from backend import recommendation_assurance as assurance
        from backend.dev_api import connect
        import json
        cases=[{'ck-100':10000,'ck-103':15000,'ck-105':20000},
               {'ck-100':17000,'ck-103':9000,'ck-105':12000},
               {'ck-100':12000,'ck-103':12000,'ck-105':12000}]
        for prices in cases:
            with self.subTest(prices=prices):
                fixture=fixture_module.RecommendationAssuranceTest('test_verified_identity_and_unknown_or_incompatible_are_distinct');fixture.setUp()
                try:
                    with connect(fixture.db) as db:
                        db.execute("UPDATE users SET diet='nonveg',allergens='[]' WHERE id=1")
                        menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
                        for restaurant in menu:
                            for dish in restaurant['dishes']:
                                if dish['id'] in prices:dish['price_paise']=prices[dish['id']]
                        db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(menu),))
                    ids=list(prices)
                    results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':i} for i in ids]}]}
                    ref=assurance.issue(fixture.db,fixture.owner,results,now=10)
                    actual=assurance.verify(fixture.db,fixture.owner,{'context_id':ref['context_id'],'candidate_ids':ids,
                        'quantity':2,'ranking':'lowest_subtotal'},now=11)
                    self.assertTrue(all(row['status']=='VERIFIED' for row in actual['candidates']))
                    expected=sorted(ids,key=lambda key:(prices[key]*2,key))
                    self.assertEqual([row['candidate_id'] for row in actual['candidates']],expected)
                    self.assertEqual([row['food_subtotal_paise'] for row in actual['candidates']],[prices[key]*2 for key in expected])
                finally:fixture.tearDown()
