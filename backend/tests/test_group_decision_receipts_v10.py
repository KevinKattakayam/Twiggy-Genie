"""Private captured-evidence receipts for group application and checkout."""
import json
import sqlite3
import unittest
from backend import collaborative_groups as groups, group_checkout, group_decision_receipts as receipts, group_proposals
from backend.dev_api import connect
from backend.tests import test_group_checkout_v7 as checkout_fixture, test_group_proposals_v7 as proposal_fixture


class GroupReceiptCheckoutTest(unittest.TestCase):
    def setUp(self):
        checkout_fixture.GroupCheckoutTest.setUp(self)
        # This private restriction does not appear in the public summary.
        with connect(self.db) as db:db.execute('UPDATE users SET allergens=? WHERE id=2',('["synthetic_private_allergen"]',))
        checkout_fixture.GroupCheckoutTest.selections(self)

    def tearDown(self):checkout_fixture.GroupCheckoutTest.tearDown(self)

    def place(self):
        preview=checkout_fixture.GroupCheckoutTest.preview(self)
        result=group_checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,preview['checkout_id'],'order')
        return preview,result

    def test_historical_verification_redaction_and_owner_isolation(self):
        preview,result=self.place();rid=result['receipt_id']
        summary=receipts.inspect(self.db,2,checkout_fixture.TOKENS[2],self.gid,rid)
        self.assertEqual(summary['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        self.assertEqual(summary['event'],'ORDER_PLACED')
        self.assertEqual(summary['current_state'],'NOT_CHECKED')
        self.assertEqual(summary['authenticity'],'NOT_ESTABLISHED')
        self.assertEqual(summary['authorization'],'NOT_GRANTED')
        self.assertNotIn('synthetic_private_allergen',json.dumps(summary))
        self.assertNotIn('constraints',json.dumps(summary));self.assertNotIn('catalog',json.dumps(summary).replace('catalog_revision',''))
        self.assertEqual(receipts.list_receipts(self.db,3,checkout_fixture.TOKENS[3],self.gid)['receipts'][0]['receipt_id'],rid)
        with self.assertRaises(groups.GroupConflict):receipts.inspect(self.db,999,checkout_fixture.TOKENS[2],self.gid,rid)
        self.assertEqual(group_checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,preview['checkout_id'],'order')['receipt_id'],rid)
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM group_decision_receipts_v1').fetchone()[0],1)

    def test_hash_and_independent_semantic_checks_detect_changed_evidence(self):
        _,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:
            raw=db.execute('SELECT payload FROM group_decision_receipts_v1 WHERE receipt_id=?',(rid,)).fetchone()[0]
            changed=json.loads(raw);changed['subtotal_paise']+=1
            db.execute('UPDATE group_decision_receipts_v1 SET payload=? WHERE receipt_id=?',(json.dumps(changed),rid))
        self.assertEqual(receipts.inspect(self.db,1,checkout_fixture.TOKENS[1],self.gid,rid)['status'],'INCONSISTENT_EVIDENCE')
        with connect(self.db) as db:db.execute('UPDATE group_decision_receipts_v1 SET payload_sha256=? WHERE receipt_id=?',(receipts._digest(changed),rid))
        self.assertEqual(receipts.inspect(self.db,1,checkout_fixture.TOKENS[1],self.gid,rid)['status'],'INCONSISTENT_EVIDENCE')

    def test_missing_authoritative_order_evidence_is_not_reported_as_committed(self):
        _,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:db.execute('DELETE FROM group_order_outbox_v1 WHERE order_id=?',(result['order_id'],))
        self.assertEqual(receipts.inspect(self.db,1,checkout_fixture.TOKENS[1],self.gid,rid)['status'],'OPERATION_EVIDENCE_MISSING')

    def test_rehashed_feasible_policy_rewrite_cannot_replace_committed_facts(self):
        _, result = self.place()
        rid = result['receipt_id']
        with connect(self.db) as db:
            raw = db.execute('SELECT payload FROM group_decision_receipts_v1 WHERE receipt_id=?', (rid,)).fetchone()[0]
            changed = json.loads(raw)
            changed['participants'][0]['policy']['budget'] += 1
            self.assertEqual(receipts._verify(changed), 'VERIFIED')
            db.execute('UPDATE group_decision_receipts_v1 SET payload=?,payload_sha256=? WHERE receipt_id=?',
                       (json.dumps(changed), receipts._digest(changed), rid))
        checked = receipts.inspect(self.db, 1, checkout_fixture.TOKENS[1], self.gid, rid)
        self.assertEqual(checked['status'], 'INCONSISTENT_EVIDENCE')

    def test_operation_assignment_must_match_captured_evidence(self):
        preview,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:
            raw=db.execute('SELECT slots FROM group_checkouts_v1 WHERE checkout_id=?',(preview['checkout_id'],)).fetchone()[0]
            slots=json.loads(raw);slots[0]['quantity']+=1
            db.execute('UPDATE group_checkouts_v1 SET slots=? WHERE checkout_id=?',(json.dumps(slots),preview['checkout_id']))
        self.assertEqual(receipts.inspect(self.db,1,checkout_fixture.TOKENS[1],self.gid,rid)['status'],'OPERATION_EVIDENCE_MISSING')

    def test_missing_historical_membership_evidence_is_not_verified(self):
        _,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:db.execute('DELETE FROM group_receipt_members_v1 WHERE receipt_id=? AND user_id=2',(rid,))
        self.assertEqual(receipts.inspect(self.db,1,checkout_fixture.TOKENS[1],self.gid,rid)['status'],'OPERATION_EVIDENCE_MISSING')

    def test_captured_verification_does_not_claim_current_catalog_freshness(self):
        _,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            for restaurant in catalog:
                for dish in restaurant['dishes']:
                    if dish['id']=='d4':dish['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        summary=receipts.inspect(self.db,1,checkout_fixture.TOKENS[1],self.gid,rid)
        self.assertEqual(summary['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        self.assertEqual(summary['current_state'],'NOT_CHECKED')

    def test_revoked_bearer_cannot_list_or_inspect(self):
        from hashlib import sha256
        _,result=self.place();rid=result['receipt_id']
        with connect(self.db) as db:db.execute('DELETE FROM tokens WHERE token_hash=?',(sha256(checkout_fixture.TOKENS[2].encode()).hexdigest(),))
        with self.assertRaises(groups.GroupConflict):receipts.list_receipts(self.db,2,checkout_fixture.TOKENS[2],self.gid)
        with self.assertRaises(groups.GroupConflict):receipts.inspect(self.db,2,checkout_fixture.TOKENS[2],self.gid,rid)

    def test_receipt_write_failure_rolls_back_group_order(self):
        preview=checkout_fixture.GroupCheckoutTest.preview(self)
        with connect(self.db) as db:db.execute("CREATE TRIGGER synthetic_receipt_failure BEFORE INSERT ON group_decision_receipts_v1 BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            group_checkout.approve(self.db,1,checkout_fixture.TOKENS[1],checkout_fixture.SESSION,self.gid,preview['checkout_id'],'order')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM group_order_outbox_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT state FROM collaborative_groups_v1 WHERE group_id=?',(self.gid,)).fetchone()[0],'ACTIVE')


class GroupReceiptProposalTest(unittest.TestCase):
    def setUp(self):proposal_fixture.GroupProposalTest.setUp(self)
    def tearDown(self):proposal_fixture.GroupProposalTest.tearDown(self)
    def test_applied_proposal_has_atomic_redacted_receipt(self):
        pid=proposal_fixture.GroupProposalTest.make(self)['proposal_id']
        for uid in (1,2,3):group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,pid)
        result=group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)
        summary=receipts.inspect(self.db,3,self.tokens[3],self.gid,result['receipt_id'])
        self.assertEqual((summary['event'],summary['status']),('PROPOSAL_APPLIED','VERIFIED_AGAINST_CAPTURED_EVIDENCE'))
        self.assertEqual(group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid)['receipt_id'],result['receipt_id'])
        with connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM group_decision_receipts_v1').fetchone()[0],1)

    def test_receipt_requires_persisted_approval_and_current_membership(self):
        pid=proposal_fixture.GroupProposalTest.make(self)['proposal_id']
        for uid in (1,2,3):group_proposals.approve(self.db,uid,self.tokens[uid],self.gid,pid)
        result=group_proposals.apply(self.db,1,self.tokens[1],self.gid,pid);rid=result['receipt_id']
        member=groups.inspect(self.db,3,self.gid)
        groups.remove_member(self.db,1,self.gid,member['member_id'],member['revision'])
        with self.assertRaises(groups.GroupConflict):receipts.inspect(self.db,3,self.tokens[3],self.gid,rid)
        self.assertEqual(receipts.inspect(self.db,1,self.tokens[1],self.gid,rid)['status'],'VERIFIED_AGAINST_CAPTURED_EVIDENCE')
        with connect(self.db) as db:db.execute('DELETE FROM group_proposal_approvals_v1 WHERE proposal_id=? AND user_id=2',(pid,))
        self.assertEqual(receipts.inspect(self.db,1,self.tokens[1],self.gid,rid)['status'],'OPERATION_EVIDENCE_MISSING')
