"""Order preference evidence comes from the captured listing, not a later catalog."""
import json
import unittest
from backend import commerce
from backend.dev_api import connect
from backend.tests import test_commerce as fixture

class OrderCuisineCaptureTest(unittest.TestCase):
    def setUp(self):fixture.CommerceTest.setUp(self)
    def tearDown(self):fixture.CommerceTest.tearDown(self)
    sync_catalog=fixture.CommerceTest.sync_catalog

    def test_committed_order_preserves_cuisine_and_spice_after_catalog_change(self):
        restaurant=next(r for r in self.fixtures if any(d['id']=='d4' for d in r['dishes']))
        restaurant['cuisine']='Synthetic Coastal'
        dish=next(d for d in restaurant['dishes'] if d['id']=='d4');dish['spice_level']=2
        self.sync_catalog()
        commerce.update_cart(self.db,1,self.fixtures,'d4',1,'add',None,None,None,None,False)
        preview=commerce.preview(self.db,1,self.fixtures,now=1000)
        order=commerce.place(self.db,1,self.fixtures,preview['confirmation_id'],now=1001)
        restaurant['cuisine']='Synthetic Mountain';dish['spice_level']=5
        self.sync_catalog()
        with connect(self.db) as db:
            snapshot=json.loads(db.execute('SELECT snapshot FROM orders WHERE id=?',(order['order_id'],)).fetchone()[0])
        self.assertEqual(snapshot['items'][0]['restaurant_cuisine'],'Synthetic Coastal')
        self.assertEqual(snapshot['items'][0]['spice_level'],2)
