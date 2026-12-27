import unittest
from contextlib import closing
from backend.tests import test_genie as fixture

class TargetedRepairHTTP(unittest.TestCase):
 setUpClass=classmethod(fixture.GenieTest.setUpClass.__func__)
 tearDownClass=classmethod(fixture.GenieTest.tearDownClass.__func__)
 make_client=fixture.GenieTest.make_client
 post=fixture.GenieTest.post
 def test_review_and_apply(self):
  with closing(self.make_client(budget=1000)) as customer,closing(self.make_client()) as other:
   self.assertEqual(self.post(customer,'cart',{'dish_id':'d1'})['result']['status'],'OK')
   before=customer.get('/api/genie/state').json()['cart']
   reviewed=self.post(customer,'cart/replacement-review',{'target_dish_id':'d1','expected_cart_version':before['cart_version'],'lower_price':True})
   self.assertEqual(reviewed['status'],'FEASIBLE');proposal=reviewed['proposals'][0]
   self.assertEqual(customer.get('/api/genie/state').json()['cart']['items'][0]['dish_id'],'d1')
   self.assertEqual(self.post(other,'proposals/apply',{'proposal_id':proposal['proposal_id']})['status'],'REJECTED')
   applied=self.post(customer,'proposals/apply',{'proposal_id':proposal['proposal_id']})
   self.assertEqual(applied['status'],'OK');self.assertEqual(applied['cart']['items'][0]['dish_id'],'d4')
   stale=customer.post('/api/genie/cart/replacement-review',json={'target_dish_id':'d4','expected_cart_version':before['cart_version']})
   self.assertEqual(stale.status_code,422)
if __name__=='__main__':unittest.main()
