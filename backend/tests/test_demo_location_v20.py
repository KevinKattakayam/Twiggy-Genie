"""Synthetic location selection uses input catalog facts, not city constants."""
import unittest
from backend.demo_location import catalog_anchor


class DemoLocationTests(unittest.TestCase):
    def test_different_city_and_catalog_order(self):
        venues=[{'id':'venue-z','city':'Moorvale','latitude':-16.2,'longitude':121.3},
                {'id':'venue-a','city':'Moorvale','latitude':-15.2,'longitude':120.3},
                {'id':'elsewhere','city':'Other','latitude':1,'longitude':2}]
        self.assertEqual(catalog_anchor(venues,' moorVALE '),(-15.2,120.3))
        self.assertEqual(catalog_anchor(list(reversed(venues)),'Moorvale'),(-15.2,120.3))
        self.assertIsNone(catalog_anchor(venues,'Unknown'))
    def test_invalid_or_missing_coordinates_are_not_invented(self):
        for value in (None,float('nan'),float('inf'),True,1000):
            self.assertIsNone(catalog_anchor([{'id':'x','city':'N','latitude':value,'longitude':1}],'N'))
        self.assertIsNone(catalog_anchor([{'id':'x','city':'N','latitude':1}],'N'))


class GuestProfileTests(unittest.TestCase):
    def test_missing_customer_facts_are_not_invented(self):
        from pydantic import ValidationError
        from backend.genie import Entry
        with self.assertRaises(ValidationError):Entry.model_validate({})
        value=Entry.model_validate({'city':'Moorvale','diet':'jain','allergens':['soy'],'budget':735})
        self.assertEqual((value.city,value.diet,value.allergens,value.budget),('Moorvale','jain',['soy'],735))

if __name__=='__main__':unittest.main()
