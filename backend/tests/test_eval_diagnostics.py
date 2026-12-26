import json
import unittest
from evals.organizer_tasks import safe_cart, safe_events
from evals.repair_benchmark import oracle, run


class DiagnosticTest(unittest.TestCase):
    def test_sensitive_strings_are_not_emitted(self):
        secret='Bearer secret-key cookie address 123 Hidden Road'
        cart={'items':[{'dish_id':secret,'name':secret,'quantity':1,'unit_price_paise':1}],
              'constraints':{'profile_allergens':[secret],'address':secret,'diet':secret}, 'address':secret}
        events={'text':[{'text':secret}], 'tool_completed':[{'tool':secret,'status':secret,'arguments':secret}]}
        result=json.dumps({'cart':safe_cart(cart),'events':safe_events(events)})
        for part in ('Bearer','secret-key','cookie','Hidden Road'):
            self.assertNotIn(part,result)

    def test_repair_outputs_match_independent_oracle_contract(self):
        result=run()
        self.assertEqual(len(result['cases']),30)
        self.assertEqual(result['summary']['adaptive']['violations'],0)
        self.assertEqual(result['summary']['rebuild']['violations'],0)
        catalog=[{'open':True,'dishes':[{'id':'d','available':True,'kind':'veg','allergens':None,'price_paise':10}]}]
        self.assertFalse(oracle({'d':1},catalog,100))

if __name__ == '__main__': unittest.main()
