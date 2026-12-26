"""Destructive tests operate only on fresh subprocess-owned /tmp databases."""
import json
import subprocess
import sys
import unittest


class RecoveryReconstructionLabTest(unittest.TestCase):
    def run_lab(self,argument=''):
        result=subprocess.run([sys.executable,'-c',
            'import json; from backend.recovery_reconstruction_lab_v9 import run; print(json.dumps(run('+argument+')))'],
            check=True,capture_output=True,text=True,timeout=60)
        return json.loads(result.stdout)

    def test_supported_cart_addition_is_reconstructed_once_and_admission_stays_fenced(self):
        result=self.run_lab()
        self.assertEqual(result['reconstruction'],'RECONSTRUCTED')
        self.assertEqual(result['repeat'],'ALREADY_RECONSTRUCTED')
        self.assertEqual(result['restored_cart_quantity'],2)
        self.assertEqual(result['reconstructed_record_count'],1)
        self.assertEqual(result['incomplete_operation_record_count'],0)
        self.assertEqual(result['incomplete_operation'],'UNRESOLVED')
        self.assertTrue(result['old_approval_invalidated'])
        self.assertTrue(result['admission_blocked'])
        self.assertGreaterEqual(result['backup_age_at_loss_seconds'],0)
        self.assertGreaterEqual(result['loss_to_fenced_result_seconds'],0)

    def test_changed_evidence_fingerprint_prestate_or_epoch_cannot_reconstruct(self):
        for fault in ('evidence','fingerprint','prestate','poststate','unaffected','epoch','incomplete'):
            with self.subTest(fault=fault):
                result=self.run_lab('fault='+repr(fault))
                self.assertTrue(result['fault_rejected'])
                self.assertEqual(result['reconstruction'],'REJECTED')
                self.assertEqual(result['reconstructed_record_count'],0)
                self.assertEqual(result['incomplete_operation_record_count'],0)
                self.assertTrue(result['old_approval_invalidated'])
                self.assertTrue(result['admission_blocked'])
