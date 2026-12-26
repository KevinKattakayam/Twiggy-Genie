"""Aggregate, independently recomputed group change receipts."""
import json
import unittest
from unittest.mock import patch
from backend import collaborative_groups as groups, group_decision_receipts as receipts, group_proposals
from backend.dev_api import connect
from backend.tests import test_group_proposals_v7 as fixture


class GroupChangeReceiptTest(unittest.TestCase):
    def setUp(self):fixture.GroupProposalTest.setUp(self)
    def tearDown(self):fixture.GroupProposalTest.tearDown(self)

    def apply(self):
        proposal=fixture.GroupProposalTest.make(self)['proposal_id']
        for uid in (1,2,3):group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,proposal)
        return group_proposals.apply(self.db,1,self.tokens[1],self.gid,proposal)['receipt_id']

    def test_summary_matches_captured_evidence_and_tampering_is_rejected(self):
        rid=self.apply();summary=receipts.inspect(self.db,2,self.tokens[2],self.gid,rid)
        self.assertEqual(summary['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        self.assertEqual(summary['change_summary']['participants_changed'],3)
        self.assertEqual(set(summary['change_summary']),{'participants_changed','portions_preserved','portions_added','portions_removed','locked_portions_preserved'})
        self.assertNotIn('allergens',json.dumps(summary));self.assertNotIn('constraints',json.dumps(summary))
        with connect(self.db) as db:
            payload=json.loads(db.execute('SELECT payload FROM group_decision_receipts_v1 WHERE receipt_id=?',(rid,)).fetchone()[0])
            payload['change_summary']['portions_preserved']+=1
            db.execute('UPDATE group_decision_receipts_v1 SET payload=?,payload_sha256=? WHERE receipt_id=?',
                       (json.dumps(payload),receipts._digest(payload),rid))
        self.assertEqual(receipts.inspect(self.db,1,self.tokens[1],self.gid,rid)['status'],'INCONSISTENT_EVIDENCE')

    def test_existing_receipts_without_summary_remain_verifiable(self):
        rid=self.apply()
        with connect(self.db) as db:
            payload=json.loads(db.execute('SELECT payload FROM group_decision_receipts_v1 WHERE receipt_id=?',(rid,)).fetchone()[0])
            del payload['change_summary']
            db.execute('UPDATE group_decision_receipts_v1 SET payload=?,payload_sha256=? WHERE receipt_id=?',
                       (json.dumps(payload),receipts._digest(payload),rid))
        summary=receipts.inspect(self.db,1,self.tokens[1],self.gid,rid)
        self.assertEqual(summary['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        self.assertNotIn('change_summary',summary)

    def test_independent_check_rejects_incorrect_capture_and_rolls_back(self):
        proposal=fixture.GroupProposalTest.make(self)['proposal_id']
        for uid in (1,2,3):group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,proposal)
        bad={'participants_changed':0,'portions_preserved':0,'portions_added':0,
             'portions_removed':0,'locked_portions_preserved':0}
        with patch.object(receipts,'_change_summary',return_value=bad):
            with self.assertRaises(groups.GroupConflict):
                group_proposals.apply(self.db,1,self.tokens[1],self.gid,proposal)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM group_proposals_v1 WHERE proposal_id=?',(proposal,)).fetchone()[0],'PREPARED')
            self.assertEqual(db.execute('SELECT count(*) FROM group_decision_receipts_v1').fetchone()[0],0)
