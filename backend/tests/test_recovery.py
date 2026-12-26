from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from backend import recovery, commerce
from backend.dev_api import connect, initialize

class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / 'test.sqlite3')
        initialize(self.db)
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)', [(1,'veg','[]','Pune',500),(2,'veg','[]','Pune',500)])
            db.executemany('INSERT INTO tokens(token_hash,user_id) VALUES(?,?)',[(recovery.digest('token-one'),1),(recovery.digest('token-two'),2)])
        commerce.setup(self.db, [])
        recovery.setup(self.db)
        with connect(self.db) as db:
            db.execute('INSERT INTO confirmations(token_hash,user_id,snapshot,expires_at) VALUES(?,?,?,?)',(recovery.digest('preview-one'),1,'{}',5000))

    def tearDown(self): self.temp.cleanup()

    def test_capability_expiry_hashing_and_owner_binding(self):
        with patch.object(recovery.time,'time',return_value=1000):
            recovery.save(self.db,'browser-one',1,'preview-one','token-one')
            self.assertEqual(recovery.lookup(self.db,'browser-one')['status'],'UNKNOWN')
            with self.assertRaisesRegex(ValueError,'earlier placement'):
                recovery.save(self.db,'second-browser',1,'preview-one','token-one')
            self.assertEqual(recovery.lookup(self.db,'browser-two')['status'],'UNAVAILABLE')
            with self.assertRaises(ValueError): recovery.save(self.db,'browser-two',2,'preview-one','token-two')
        with patch.object(recovery.time,'time',return_value=1000+recovery.TTL_SECONDS):
            self.assertEqual(recovery.lookup(self.db,'browser-one')['status'],'UNAVAILABLE')
        with sqlite3.connect(self.db) as db:
            stored=str(db.execute('SELECT * FROM genie_recovery').fetchall())
            for secret in ('browser-one','preview-one','token-one'): self.assertNotIn(secret,stored)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    def test_concurrent_sessions_reserve_one_unresolved_attempt(self):
        ready = Barrier(2)

        def reserve(cookie):
            ready.wait(timeout=3)
            try:
                recovery.save(self.db,cookie,1,'preview-one','token-one')
                return 'reserved'
            except recovery.PlacementPending:
                return 'blocked'

        with ThreadPoolExecutor(max_workers=2) as threads:
            self.assertCountEqual(threads.map(reserve, ('one','two')), ('reserved','blocked'))

    def test_approval_retry_only_returns_a_matching_committed_order(self):
        with patch.object(recovery.time,'time',return_value=1000):
            recovery.save(self.db,'browser-one',1,'preview-one','token-one',
                          review_id='review-secret-000001',review_stage='order')
            self.assertEqual(recovery.lookup_approval(self.db,'browser-one','review-secret-000001','order')['status'],'UNKNOWN')
            self.assertEqual(recovery.lookup_approval(self.db,'browser-two','review-secret-000001','order')['status'],'UNAVAILABLE')
            self.assertEqual(recovery.lookup_approval(self.db,'browser-one','wrong-review-000001','order')['status'],'UNAVAILABLE')
            self.assertEqual(recovery.lookup_approval(self.db,'browser-one','review-secret-000001','high_value')['status'],'UNAVAILABLE')
            with connect(self.db) as db:
                db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)',
                           ('order-one',1,recovery.digest('preview-one'),'{}',1000))
            result=recovery.lookup_approval(self.db,'browser-one','review-secret-000001','order')
            self.assertEqual((result['status'],result['order']['order_id']),('OK','order-one'))
            with connect(self.db) as db:
                stored=str(db.execute('SELECT * FROM genie_approval_retries').fetchall())
                self.assertNotIn('review-secret-000001',stored)
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        with patch.object(recovery.time,'time',return_value=1000+recovery.TTL_SECONDS):
            self.assertEqual(recovery.lookup_approval(self.db,'browser-one','review-secret-000001','order')['status'],'UNAVAILABLE')

    def test_new_confirmation_cannot_inherit_old_review_identity(self):
        with patch.object(recovery.time,'time',return_value=1000):
            recovery.save(self.db,'browser-one',1,'preview-one','token-one',review_id='review-secret-000001',review_stage='order')
            with connect(self.db) as db:
                db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)',
                           ('order-one',1,recovery.digest('preview-one'),'{}',1000))
                db.execute('INSERT INTO confirmations(token_hash,user_id,snapshot,expires_at) VALUES(?,?,?,?)',
                           (recovery.digest('preview-two'),1,'{}',5000))
            recovery.save(self.db,'browser-one',1,'preview-two','token-one')
            self.assertEqual(recovery.lookup_approval(self.db,'browser-one','review-secret-000001','order')['status'],'UNAVAILABLE')

    def test_review_evidence_failure_rolls_back_recovery_reservation(self):
        with connect(self.db) as db:
            db.execute("CREATE TRIGGER reject_retry BEFORE INSERT ON genie_approval_retries BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with patch.object(recovery.time,'time',return_value=1000):
            with self.assertRaises(sqlite3.IntegrityError):
                recovery.save(self.db,'browser-one',1,'preview-one','token-one',
                              review_id='review-secret-000001',review_stage='order')
            self.assertEqual(recovery.lookup(self.db,'browser-one')['status'],'UNAVAILABLE')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM genie_recovery').fetchone()[0],0)

    def test_missing_and_invalid_databases_fail_closed_without_creation(self):
        missing=str(Path(self.temp.name)/'missing.sqlite3')
        self.assertEqual(recovery.lookup(missing,'browser')['status'],'UNAVAILABLE')
        self.assertFalse(Path(missing).exists())
        with self.assertRaises(FileNotFoundError): recovery.save(missing,'browser',1,'preview','token')
        self.assertFalse(Path(missing).exists())
        invalid=Path(self.temp.name)/'invalid.sqlite3'; invalid.write_text('not a database')
        self.assertEqual(recovery.lookup(str(invalid),'browser')['status'],'UNAVAILABLE')

if __name__ == '__main__': unittest.main()
