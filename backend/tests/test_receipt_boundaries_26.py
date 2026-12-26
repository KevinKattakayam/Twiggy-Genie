"""Receipt quotas and migration-like initialization, with synthetic data only."""
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from backend import decision_receipt
from backend.dev_api import connect, initialize


def receipt(n,extra=''):
    return {'payload':{'intent_revision':n,'state_fingerprint':'state','assignment':{'meal':'dish'},
                       'created_at_unix':1,'extra':extra},'sha256':'synthetic'}


class ReceiptBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=str(Path(self.tmp.name)/'receipts.sqlite')
        initialize(self.path)
        with connect(self.path) as db:
            db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Vedar',10)")
            decision_receipt.setup(db)
    def tearDown(self):self.tmp.cleanup()

    def put(self,value):
        with connect(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            return decision_receipt.store(db,1,value)

    def test_initialization_preserves_existing_rows_and_is_repeatable(self):
        with connect(self.path) as db:
            decision_receipt.setup(db);decision_receipt.setup(db)
            self.assertEqual(db.execute('SELECT city FROM users WHERE id=1').fetchone()[0],'Vedar')
            self.assertEqual(db.execute('SELECT count(*) FROM allocation_receipts_v1').fetchone()[0],0)

    def test_capacity_duplicate_and_oversize_do_not_corrupt_history(self):
        with patch.object(decision_receipt,'MAX_RECEIPTS_PER_OWNER',2),patch.object(decision_receipt,'MAX_RECEIPT_BYTES',300):
            first=self.put(receipt(1));self.assertEqual(self.put(receipt(1)),first)
            with self.assertRaisesRegex(ValueError,'size limit'):self.put(receipt(3,'x'*400))
            self.put(receipt(2))
            with self.assertRaisesRegex(ValueError,'retention limit'):self.put(receipt(3))
            self.assertEqual(self.put(receipt(1)),first)
            with connect(self.path) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM allocation_receipts_v1').fetchone()[0],2)
                self.assertEqual(decision_receipt.load(db,1,first[0]),first[1])

    def test_stored_identity_mismatch_and_untransactional_write_rejected(self):
        identity,_=self.put(receipt(1))
        with connect(self.path) as db:
            with self.assertRaisesRegex(ValueError,'active transaction'):
                decision_receipt.store(db,1,receipt(2))
            tampered=receipt(9)
            db.execute('UPDATE allocation_receipts_v1 SET content=? WHERE receipt_id=?',(json.dumps(tampered),identity))
        with connect(self.path) as db:
            with self.assertRaisesRegex(ValueError,'identity mismatch'):decision_receipt.load(db,1,identity)

    def test_concurrent_serialized_creation_cannot_exceed_quota(self):
        barrier=threading.Barrier(2)
        def attempt(n):
            barrier.wait(timeout=5)
            try:self.put(receipt(n));return 'stored'
            except ValueError:return 'full'
        with patch.object(decision_receipt,'MAX_RECEIPTS_PER_OWNER',1),ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(attempt,[1,2]))
        self.assertCountEqual(outcomes,['stored','full'])
        with connect(self.path) as db:self.assertEqual(db.execute('SELECT count(*) FROM allocation_receipts_v1').fetchone()[0],1)
