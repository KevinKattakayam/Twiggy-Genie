"""Ordered restore of a direct cart transition and an independent checkout."""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from backend import cart_edit_journal, cart_reconstruction_evidence as cart, commerce
from backend import group_checkout_reconstruction as group_evidence
from backend import group_fractional_checkout as checkout
from backend import ordered_reconstruction as ordered, order_evidence_export
from backend import placement_reconstruction_evidence as placement, restore_lab
from backend import proposal_reconstruction_evidence as proposal_evidence, proposals
from hashlib import sha256
from backend.dev_api import connect
from backend.tests import test_group_checkout_reconstruction_v27 as fixture
from backend.tests import test_group_checkout_v7 as group_fixture
from backend.tests.test_commerce import FIXTURE


class OrderedCartRecoveryTest(unittest.TestCase):
    def setUp(self):
        original = restore_lab.backup

        def backup_with_another_cart(database, reference, destination):
            with closing(connect(database)) as db, db:
                db.execute(
                    'INSERT INTO users (id,diet,allergens,city,budget) SELECT ?,diet,allergens,city,? FROM users WHERE id=?',
                    (5, 900, 4),
                )
            commerce.update_cart(database, 5, FIXTURE, 'd4', 1, 'add', None, None, None, None, False)
            return original(database, reference, destination)

        with patch.object(restore_lab, 'backup', side_effect=backup_with_another_cart):
            fixture.GroupReconstructionTests.setUp(self)
        placement.enable(self.db, str(self.backup), str(self.ref), str(self.keys))
        cart.enable(self.db, str(self.backup))
        ordered.enable(self.db, str(self.backup), str(self.ref), str(self.keys))

    tearDown = fixture.GroupReconstructionTests.tearDown
    restore = fixture.GroupReconstructionTests.restore
    captured = fixture.GroupReconstructionTests.captured

    def _edit(self, version=1, quantity=2, user_id=4):
        operation = f'synthetic_ordered_cart_edit_{user_id}_{version}'
        workflow = f'synthetic_ordered_cart_flow_{user_id}_{version}'
        cart_edit_journal.prepare(self.db, user_id, operation, workflow, 'd4', quantity, 'set', version)
        cart_edit_journal.dispatch(self.db, user_id, operation)
        cart_edit_journal.apply(self.db, user_id, operation, workflow, 'd4', quantity, 'set', version)
        cart_edit_journal.reconcile(self.db, user_id, operation)
        artifact = cart.export(self.db, user_id, operation)
        return self.dest / (artifact['evidence_id'] + '.json')

    def _ordered(self, sequence):
        entry = ordered.export(self.db, sequence, str(self.ref), str(self.keys))
        return self.dest / (entry['evidence_id'] + '.json'), entry['status']

    def test_edit_and_checkout_restore_in_order_without_replay(self):
        self._edit()
        order, _ = self.captured()
        first, status = self._ordered(1)
        self.assertEqual(status, 'EXPORTED')
        second, status = self._ordered(2)
        self.assertEqual(status, 'EXPORTED')
        self.restore()
        def reconstruct(path):
            return ordered.reconstruct_fenced(self.db, str(self.ref), path, str(self.backup), str(self.keys))
        with patch.object(cart_edit_journal, 'apply', side_effect=AssertionError('Unexpected edit replay')), \
             patch.object(checkout, 'approve', side_effect=AssertionError('Unexpected approval replay')):
            with self.assertRaises(restore_lab.RecoveryBlocked):
                reconstruct(second)
            self.assertEqual(reconstruct(first)['status'], 'RECONSTRUCTED')
            self.assertEqual(reconstruct(second)['status'], 'RECONSTRUCTED')
            self.assertEqual(reconstruct(second)['admission'], 'BLOCKED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=4').fetchone(), (2,))
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id=?', (order['order_id'],)).fetchone(), (1,))

    def test_consecutive_edits_and_coordinator_interruption_recover(self):
        self._edit(1)
        successor = self._edit(2, 1)
        self.captured()
        paths = [self._ordered(sequence)[0] for sequence in (1, 2, 3)]
        self.restore()

        def reconstruct(path):
            return ordered.reconstruct_fenced(self.db, str(self.ref), path, str(self.backup), str(self.keys))

        self.assertEqual(reconstruct(paths[0])['status'], 'RECONSTRUCTED')
        self.assertEqual(reconstruct(paths[1])['status'], 'RECONSTRUCTED')
        # The commerce handler committed, but its coordinator marker was lost.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('DELETE FROM ordered_reconstruction_applied_v1 WHERE sequence=2')
        self.assertEqual(reconstruct(paths[1])['status'], 'RECONSTRUCTED')
        source_bytes = successor.read_bytes()
        successor.write_bytes(b'{}')
        with self.assertRaises(restore_lab.RecoveryBlocked):
            reconstruct(paths[2])
        successor.write_bytes(source_bytes)
        with closing(sqlite3.connect(self.db)) as db, db:
            original = db.execute('SELECT payload FROM cart_reconstruction_evidence_v1 WHERE sequence=1').fetchone()[0]
            db.execute("UPDATE cart_reconstruction_evidence_v1 SET payload='{}' WHERE sequence=1")
        with self.assertRaises(restore_lab.RecoveryBlocked):
            reconstruct(paths[2])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE cart_reconstruction_evidence_v1 SET payload=? WHERE sequence=1', (original,))
        self.assertEqual(reconstruct(paths[2])['status'], 'RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=4').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT version FROM cart_settings WHERE user_id=4').fetchone(), (3,))
            self.assertEqual(db.execute('SELECT count(*) FROM cart_reconstruction_evidence_v1').fetchone(), (2,))

    def test_cart_evidence_missing_blocks_reconstruction(self):
        source = self._edit()
        record, status = self._ordered(1)
        self.assertEqual(status, 'EXPORTED')
        source.unlink()
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            ordered.reconstruct_fenced(self.db, str(self.ref), record, str(self.backup), str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=4').fetchone(), (1,))

    def test_interleaved_cart_owners_and_group_checkout_reconstruct(self):
        self._edit(1, 2, user_id=4)
        self._edit(1, 3, user_id=5)
        first_group, group_path = self.captured()
        self._edit(2, 1, user_id=4)
        self._edit(2, 2, user_id=5)
        second_group = checkout.approve(
            self.db, 1, group_fixture.TOKENS[1], group_fixture.SESSION,
            self.other_group, self.other_draft['checkout_id'], 'order',
        )
        group_evidence.export(self.db, 1, self.other_group, self.other_draft['checkout_id'], str(self.ref), str(self.keys))
        journal = [self._ordered(sequence)[0] for sequence in range(1, 7)]
        self.restore()
        with self.assertRaisesRegex(restore_lab.RecoveryBlocked, 'has not been reconstructed'):
            group_evidence.reconstruct_fenced(
                self.db, str(self.ref), group_path, str(self.backup), str(self.keys), verify_only=True,
            )
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone(), (0,))
        for path in journal:
            result = ordered.reconstruct_fenced(self.db, str(self.ref), path, str(self.backup), str(self.keys))
            self.assertEqual((result['status'], result['admission']), ('RECONSTRUCTED', 'BLOCKED'))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute(
                'SELECT user_id,quantity FROM cart_items WHERE user_id IN (4,5) ORDER BY user_id',
            ).fetchall(), [(4, 1), (5, 2)])
            self.assertEqual(db.execute(
                'SELECT count(*) FROM orders WHERE id IN (?,?)', (first_group['order_id'], second_group['order_id']),
            ).fetchone(), (2,))

    def test_cart_capture_interruption_rolls_back_effect(self):
        capture = ordered.capture
        def interrupted(*args):
            capture(*args)
            raise order_evidence_export.EvidenceError('Synthetic journal failure')
        with patch.object(ordered, 'capture', side_effect=interrupted):
            with self.assertRaises(order_evidence_export.EvidenceError):
                self._edit()
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=4').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM cart_reconstruction_evidence_v1').fetchone(), (0,))
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_journal_v1').fetchone(), (0,))


class OrderedProposalCartRecoveryTest(unittest.TestCase):
    def setUp(self):
        original = restore_lab.backup
        def backup_with_review(database, reference, destination):
            self.token = proposals.create(database, 4, 'cart_edit', target='d4',
                cart_edit={'operation':'set','quantity':2})['proposals'][0]['proposal_id']
            return original(database, reference, destination)
        with patch.object(restore_lab, 'backup', side_effect=backup_with_review):
            fixture.GroupReconstructionTests.setUp(self)
        placement.enable(self.db, str(self.backup), str(self.ref), str(self.keys))
        cart.enable(self.db, str(self.backup))
        proposal_evidence.enable(self.db, str(self.backup), str(self.ref), str(self.keys))
        ordered.enable(self.db, str(self.backup), str(self.ref), str(self.keys))

    tearDown = fixture.GroupReconstructionTests.tearDown
    restore = fixture.GroupReconstructionTests.restore
    captured = fixture.GroupReconstructionTests.captured
    _edit = OrderedCartRecoveryTest._edit
    _ordered = OrderedCartRecoveryTest._ordered

    def test_review_then_cart_edit_then_checkout_recover_without_replay(self):
        proposals.apply(self.db, 4, self.token)
        proposal_evidence.export(self.db, 4, sha256(self.token.encode()).hexdigest(), str(self.ref), str(self.keys))
        cart_path = self._edit(version=2, quantity=1)
        order, _ = self.captured()
        paths = [self._ordered(sequence)[0] for sequence in (1, 2, 3)]
        self.restore()
        def reconstruct(path):
            return ordered.reconstruct_fenced(self.db, str(self.ref), path, str(self.backup), str(self.keys))
        with patch.object(proposals, 'apply', side_effect=AssertionError('must not replay review')), \
             patch.object(cart_edit_journal, 'apply', side_effect=AssertionError('must not replay edit')), \
             patch.object(checkout, 'approve', side_effect=AssertionError('must not replay checkout')):
            self.assertEqual(reconstruct(paths[0])['status'], 'RECONSTRUCTED')
            self.assertEqual(reconstruct(paths[1])['status'], 'RECONSTRUCTED')
            original = cart_path.read_bytes()
            cart_path.write_bytes(b'{}')
            with self.assertRaises(restore_lab.RecoveryBlocked): reconstruct(paths[2])
            cart_path.write_bytes(original)
            self.assertEqual(reconstruct(paths[2])['status'], 'RECONSTRUCTED')
            self.assertEqual(reconstruct(paths[2])['status'], 'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=4').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id=?', (order['order_id'],)).fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_applied_v1').fetchone(), (3,))
