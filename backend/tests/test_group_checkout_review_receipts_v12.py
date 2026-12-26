"""Checkout review receipt is historical, non-authorizing, and private."""
import json
import sqlite3
import unittest

from backend import collaborative_groups as groups, group_checkout, group_decision_receipts as receipts
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as fixture


class GroupCheckoutReviewReceipts(unittest.TestCase):
    def setUp(self):
        fixture.GroupCheckoutTest.setUp(self)
        fixture.GroupCheckoutTest.selections(self)

    def tearDown(self):fixture.GroupCheckoutTest.tearDown(self)

    def preview(self):return fixture.GroupCheckoutTest.preview(self)

    def test_review_receipt_is_verified_non_authorizing_and_private(self):
        with connect(self.db) as db:
            db.execute('UPDATE users SET allergens=? WHERE id=2',('["synthetic_sensitive_allergen"]',))
        review=self.preview();rid=review['receipt_id']
        summary=receipts.inspect(self.db,2,fixture.TOKENS[2],self.gid,rid)
        self.assertEqual(summary['event'],'CHECKOUT_PREPARED')
        self.assertEqual(summary['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        self.assertEqual(summary['authorization'],'NOT_GRANTED')
        self.assertEqual(summary['authenticity'],'NOT_ESTABLISHED')
        self.assertEqual(summary['current_state'],'NOT_CHECKED')
        self.assertNotIn('synthetic_sensitive_allergen',json.dumps(summary))
        with self.assertRaises(groups.GroupConflict):receipts.inspect(self.db,999,fixture.TOKENS[2],self.gid,rid)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT consumed FROM confirmations').fetchone()[0],0)
        self.assertIn(rid,[r['receipt_id'] for r in receipts.list_receipts(self.db,1,fixture.TOKENS[1],self.gid)['receipts']])

    def test_deleting_review_preserves_checkout_and_does_not_regenerate(self):
        review=self.preview();rid=review['receipt_id']
        with connect(self.db) as db:
            captured=json.loads(db.execute('SELECT payload FROM group_checkout_review_receipts_v1 WHERE receipt_id=?',(rid,)).fetchone()[0])
        self.assertEqual(receipts.erase(self.db,2,fixture.TOKENS[2],self.gid,rid)['status'],'REMOVED')
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(groups.GroupConflict):receipts.store(db,captured)
            db.rollback()
        result=group_checkout.approve(self.db,1,fixture.TOKENS[1],fixture.SESSION,self.gid,review['checkout_id'],'order')
        self.assertEqual(result['status'],'COMMITTED')
        self.assertEqual(receipts.erase(self.db,2,fixture.TOKENS[2],self.gid,rid)['status'],'ALREADY_REMOVED')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM group_checkout_review_receipts_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)

    def test_review_receipt_failure_rolls_back_checkout(self):
        with connect(self.db) as db:
            db.execute("CREATE TRIGGER synthetic_review_receipt_failure BEFORE INSERT ON group_checkout_review_receipts_v1 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.preview()
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM group_checkouts_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM confirmations').fetchone()[0],0)

    def test_missing_or_changed_checkout_is_not_accepted_as_evidence(self):
        review=self.preview()
        with connect(self.db) as db:
            row=db.execute('SELECT slots FROM group_checkouts_v1 WHERE checkout_id=?',(review['checkout_id'],)).fetchone()
            slots=json.loads(row[0]);slots[0]['quantity']+=1
            db.execute('UPDATE group_checkouts_v1 SET slots=? WHERE checkout_id=?',(json.dumps(slots),review['checkout_id']))
        self.assertEqual(receipts.inspect(self.db,1,fixture.TOKENS[1],self.gid,review['receipt_id'])['status'],'OPERATION_EVIDENCE_MISSING')
