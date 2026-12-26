"""Atomic owner-scoped cart operation evidence; invented IDs only."""
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from backend import commerce
from backend.dev_api import connect,initialize


class CartOperationTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=str(Path(self.tmp.name)/'cart.sqlite')
        initialize(self.db)
        with connect(self.db) as db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL REFERENCES users(id),dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[(1,'veg','[]','Pune',1000),(2,'veg','[]','Pune',1000)])
        self.catalog=json.loads((Path(__file__).parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']
        commerce.setup(self.db,self.catalog)
    def tearDown(self):self.tmp.cleanup()
    def add(self,uid=1,quantity=1,operation_id='operation_test_000001',version=0):
        return commerce.update_cart(self.db,uid,self.catalog,'d4',quantity,'add',None,None,None,None,False,
             expected_cart_version=version,operation_id=operation_id,workflow_id='workflow_test_0000001')

    def test_commit_retry_conflict_restart_and_owner_isolation(self):
        first=self.add();retry=self.add()
        self.assertFalse(first['operation']['replayed']);self.assertTrue(retry['operation']['replayed'])
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'][0]['quantity'],1)
        self.assertEqual(commerce.cart_operation_status(self.db,1,'operation_test_000001')['status'],'COMMITTED')
        self.assertEqual(commerce.cart_operation_status(self.db,2,'operation_test_000001')['status'],'UNKNOWN')
        with self.assertRaises(commerce.Rejected):self.add(quantity=2)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],1)
        with self.assertRaises(commerce.Rejected):self.add(operation_id='operation_test_000002',version=0)
        self.assertEqual(commerce.cart_operation_status(self.db,1,'operation_test_000002')['status'],'UNKNOWN')

    def test_insert_failure_rolls_back_cart_and_journal(self):
        real=connect
        class Broken:
            def __init__(self,path):self.db=real(path)
            def __getattr__(self,key):return getattr(self.db,key)
            def __enter__(self):self.db.__enter__();return self
            def __exit__(self,*args):return self.db.__exit__(*args)
            def execute(self,sql,*args):
                if sql.startswith('INSERT INTO cart_operations_v1'):raise sqlite3.OperationalError('synthetic failure')
                return self.db.execute(sql,*args)
        with patch.object(commerce,'connect',side_effect=Broken):
            with self.assertRaises(sqlite3.OperationalError):self.add()
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'],[])
        self.assertEqual(commerce.cart_operation_status(self.db,1,'operation_test_000001')['status'],'UNKNOWN')

    def test_overlapping_same_id_is_applied_once(self):
        gate=threading.Barrier(2,timeout=5)
        def work(_):gate.wait();return self.add()['operation']['replayed']
        with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(work,range(2)))
        self.assertCountEqual(outcomes,[True,False])
        self.assertEqual(commerce.view(self.db,1,self.catalog)['items'][0]['quantity'],1)
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],1)
