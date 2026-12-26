"""Process-isolated synthetic primary-loss acceptance, not production DR."""
import json
import subprocess
import sys
import unittest


class IndependentRecoveryLabTest(unittest.TestCase):
    def run_lab(self, argument=''):
        result = subprocess.run([sys.executable, '-c',
            'import json; from backend.independent_recovery_lab_v8 import run; print(json.dumps(run(' + argument + ')))'],
            check=True, capture_output=True, text=True, timeout=60)
        return json.loads(result.stdout)

    def test_disposable_primary_loss_detects_missing_captured_commit_and_stays_fenced(self):
        value = self.run_lab()
        self.assertTrue(value['primary_removed'])
        self.assertTrue(value['backup_integrity_verified'])
        self.assertEqual(value['restored_state'], 'RECONCILIATION_REQUIRED')
        self.assertTrue(value['admission_blocked'])
        self.assertEqual(value['restored_epoch'], value['previous_epoch'] + 1)
        self.assertTrue(value['old_approval_invalidated'])
        self.assertEqual(value['captured_committed_operations'], 2)
        self.assertEqual(value['restored_committed_operations'], 1)
        self.assertEqual(value['missing_captured_commits'], 1)
        self.assertEqual(value['restored_cart_quantity'], 1)
        self.assertEqual(value['synthetic_provider_attempt'], 'UNKNOWN')
        self.assertFalse(value['automatic_reconstruction'])
        self.assertGreaterEqual(value['observed_backup_age_at_loss_seconds'], 0)
        self.assertGreaterEqual(value['observed_loss_to_fenced_restore_seconds'], 0)

    def test_corrupt_independent_evidence_or_backup_never_restores(self):
        for target in ('backup', 'evidence'):
            with self.subTest(target=target):
                value = self.run_lab('damage=' + repr(target))
                self.assertTrue(value['integrity_rejected'])
                self.assertEqual(value['restored_state'], 'RESTORE_PREPARED')
                self.assertTrue(value['admission_blocked'])
                self.assertFalse(value['database_restored'])


if __name__ == '__main__':
    unittest.main()
