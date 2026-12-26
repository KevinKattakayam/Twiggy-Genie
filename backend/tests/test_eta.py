import unittest

from backend.commerce import Rejected, snapshot
from backend.eta import estimate_minutes


class ETATest(unittest.TestCase):
    def test_distance_rounding_and_unknown(self):
        self.assertEqual(estimate_minutes((0,0),(0,0),14),14)
        self.assertEqual(estimate_minutes((0,0),(0,.01),14),18)
        for origin,destination,prep in [((None,0),(0,0),14),((91,0),(0,0),14),((0,0),(0,181),14),
                                        ((0,0),(0,float('nan')),14),((0,0),(0,0),None),((0,0),(0,0),-1)]:
            self.assertIsNone(estimate_minutes(origin,destination,prep))

    def test_hard_limit_rejects_late_and_unknown(self):
        user = {'diet':'veg','allergens':[],'city':'Pune','budget':50,'address':'','latitude':0,'longitude':0}
        cart = {'request_allergens':[],'budget_paise':None,'version':1,'max_eta_minutes':14}
        dish = {'id':'d','name':'Dal','kind':'veg','jain_friendly':True,'allergens':[],'available':True,
                'prep_minutes':14,'price_paise':100}
        restaurant = {'id':'r','name':'Sample','city':'Pune','open':True,'latitude':0,'longitude':0,'dishes':[dish]}
        self.assertEqual(snapshot(user,cart,{'d':1},[restaurant])['eta_minutes'],14)
        with self.assertRaisesRegex(Rejected,'exceeds'):
            snapshot(user,{**cart,'max_eta_minutes':13},{'d':1},[restaurant])
        with self.assertRaisesRegex(Rejected,'unavailable'):
            snapshot({**user,'longitude':None},cart,{'d':1},[restaurant])

    def test_multiple_items_take_slowest_preparation(self):
        user = {'diet':'veg','allergens':[],'city':'Pune','budget':50,'address':'','latitude':0,'longitude':.01}
        cart = {'request_allergens':[],'budget_paise':None,'version':1,'max_eta_minutes':24}
        dish = {'id':'fast','name':'Dal','kind':'veg','jain_friendly':True,'allergens':[],'available':True,
                'prep_minutes':14,'price_paise':100}
        restaurant = {'id':'r','name':'Sample','city':'Pune','open':True,'latitude':0,'longitude':0,
                      'dishes':[dish,{**dish,'id':'slow','prep_minutes':20}]}
        chosen = {'fast':1,'slow':2}
        self.assertEqual(snapshot(user,cart,chosen,[restaurant])['eta_minutes'],24)
        restaurant['dishes'][1]['prep_minutes'] = None
        with self.assertRaisesRegex(Rejected,'unavailable'):
            snapshot(user,cart,chosen,[restaurant])
