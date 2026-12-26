"""Group receipt erasure affects captured evidence, never committed commerce."""
import unittest
import json
import sqlite3
from hashlib import sha256
from backend import collaborative_groups as groups, group_checkout, group_decision_receipts as receipts, group_proposals
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as checkout, test_group_proposals_v7 as proposal


class ReceiptRetentionTest(unittest.TestCase):
    def setUp(self):
        checkout.GroupCheckoutTest.setUp(self)
        checkout.GroupCheckoutTest.selections(self)

    def tearDown(self):checkout.GroupCheckoutTest.tearDown(self)

    def place(self):
        preview=checkout.GroupCheckoutTest.preview(self)
        result=group_checkout.approve(self.db,1,checkout.TOKENS[1],checkout.SESSION,self.gid,preview['checkout_id'],'order')
        return preview,result

    def test_participant_erasure_preserves_order_and_retry(self):
        preview,result=self.place();rid=result['receipt_id']
        with self.assertRaises(groups.GroupConflict):
            receipts.erase(self.db,999,checkout.TOKENS[2],self.gid,rid)
        with connect(self.db) as db:payload=json.loads(db.execute('SELECT payload FROM group_decision_receipts_v1 WHERE receipt_id=?',(rid,)).fetchone()[0])
        self.assertEqual(receipts.erase(self.db,2,checkout.TOKENS[2],self.gid,rid)['status'],'REMOVED')
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(groups.GroupConflict):receipts.store(db,payload)
            db.rollback()
        self.assertEqual(receipts.erase(self.db,2,checkout.TOKENS[2],self.gid,rid)['status'],'ALREADY_REMOVED')
        with self.assertRaises(groups.GroupConflict):receipts.inspect(self.db,1,checkout.TOKENS[1],self.gid,rid)
        replay=group_checkout.approve(self.db,1,checkout.TOKENS[1],checkout.SESSION,self.gid,preview['checkout_id'],'order')
        self.assertEqual(replay['order_id'],result['order_id'])
        self.assertIsNone(replay['receipt_id'])
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_outbox_v1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM group_receipt_members_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT reason FROM group_receipt_retirements_v1').fetchone()[0],'PARTICIPANT_REQUEST')

    def test_erasure_rolls_back_if_retirement_marker_fails(self):
        _,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:
            db.execute("CREATE TRIGGER reject_retirement BEFORE INSERT ON group_receipt_retirements_v1 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):receipts.erase(self.db,2,checkout.TOKENS[2],self.gid,rid)
        self.assertEqual(receipts.inspect(self.db,1,checkout.TOKENS[1],self.gid,rid)['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')

    def test_revoked_bearer_cannot_remove(self):
        _,result=self.place()
        with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(sha256(checkout.TOKENS[2].encode()).hexdigest(),))
        with self.assertRaises(groups.GroupConflict):receipts.erase(self.db,2,checkout.TOKENS[2],self.gid,result['receipt_id'])
        self.assertEqual(receipts.inspect(self.db,1,checkout.TOKENS[1],self.gid,result['receipt_id'])['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')

    def test_operator_purge_is_explicit_bounded_and_preserves_order(self):
        _,result=self.place()
        with connect(self.db) as db:db.execute('UPDATE group_decision_receipts_v1 SET created_at=100 WHERE receipt_id=?',(result['receipt_id'],))
        with self.assertRaises(ValueError):receipts.purge_expired(self.db,retention_seconds=1)
        self.assertEqual(receipts.purge_expired(self.db,retention_seconds=86400,now=86500,limit=1),{'retired':1,'has_more':False})
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT reason FROM group_receipt_retirements_v1').fetchone()[0],'RETENTION_EXPIRED')


class FormerParticipantTest(unittest.TestCase):
    def setUp(self):proposal.GroupProposalTest.setUp(self)
    def tearDown(self):proposal.GroupProposalTest.tearDown(self)

    def test_removed_participant_can_remove_their_historical_evidence(self):
        pid=proposal.GroupProposalTest.make(self)['proposal_id']
        for uid in (1,2,3):group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,pid)
        rid=group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)['receipt_id']
        member=groups.inspect(self.db,3,self.gid)
        groups.remove_member(self.db,1,self.gid,member['member_id'],member['revision'])
        self.assertEqual(receipts.erase(self.db,3,self.tokens[3],self.gid,rid)['status'],'REMOVED')
        with self.assertRaises(groups.GroupConflict):receipts.inspect(self.db,1,self.tokens[1],self.gid,rid)
