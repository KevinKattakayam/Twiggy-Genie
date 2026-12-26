"""Sequence coverage detects observed gaps but never asserts a complete tail."""
from contextlib import closing
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import time
import unittest

from backend import cart_lifecycle, cart_reconstruction_evidence as evidence, order_lifecycle_outbox, restore_lab
from backend.dev_api import connect
from backend.tests import test_cart_reconstruction_evidence_v12 as fixtures


def killed_before_reference_ack(path,queue):
    from unittest.mock import patch
    original=restore_lab._write
    def pause(ref,record):
        if record.get('cart_evidence_coverage_v1'):
            queue.put('evidence-published')
            time.sleep(30)
        return original(ref,record)
    with patch.object(restore_lab,'_write',pause):
        evidence.run_once(path,'old-worker',now=100,lease_seconds=10)


class CartEvidenceCoverageTest(unittest.TestCase):
    setUp=fixtures.CartEvidenceRecoveryTest.setUp
    tearDown=fixtures.CartEvidenceRecoveryTest.tearDown

    def add(self,index):
        op='synthetic_coverage_operation_%02d'%index
        workflow='synthetic_coverage_workflow_%02d'%index
        fixtures.fixture._add(self.db,self.catalog,op,workflow,index)
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'COMMITTED')
        return op

    def test_exported_sequence_gap_and_missing_file_after_primary_loss(self):
        for index in range(1,4):
            self.add(index)
            self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        result=evidence.inspect_coverage(self.ref,str(self.dest))
        self.assertEqual(result['status'],'OBSERVED_EXPORTS_VERIFIED')
        self.assertEqual(result['observed_exports'],3)
        self.assertEqual(result['missing_sequences'],0)
        self.assertEqual(result['tail'],'UNKNOWN')
        # A later committed mutation is deliberately never exported. No claim
        # of completeness is possible, even with a contiguous observed prefix.
        self.add(4)
        self.db.unlink()
        self.assertEqual(evidence.inspect_coverage(self.ref,str(self.dest))['tail'],'UNKNOWN')
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref)
            stream=next(iter(record['cart_evidence_coverage_v1'].values()))
            second=stream['entries'].pop('2')['evidence_id']
            restore_lab._write(ref,record)
        result=evidence.inspect_coverage(self.ref,str(self.dest))
        self.assertEqual(result['status'],'GAPS_DETECTED')
        self.assertEqual(result['missing_sequences'],1)
        self.assertEqual(result['unindexed_anchors'],1)
        # Independent of the missing index entry, a missing anchored file is
        # reported unavailable and is never interpreted as noncommit.
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref)
            stream=next(iter(record['cart_evidence_coverage_v1'].values()))
            first=stream['entries']['1']['evidence_id']
        (self.dest/(first+'.json')).unlink()
        result=evidence.inspect_coverage(self.ref,str(self.dest))
        self.assertEqual(result['unavailable_evidence'],1)
        self.assertEqual(result['tail'],'UNKNOWN')
        self.assertTrue((self.dest/(second+'.json')).exists())
        output=subprocess.check_output([sys.executable,'-m','backend.cart_reconstruction_evidence',
            '--coverage-reference',str(self.ref),'--coverage-directory',str(self.dest)],text=True)
        self.assertEqual(json.loads(output)['status'],'GAPS_DETECTED')
        self.assertNotIn('synthetic-private-allergen',output)

    def test_unindexed_legacy_and_conflicting_sequence_are_not_success(self):
        self.assertEqual(evidence.inspect_coverage(self.ref,str(self.dest))['status'],'NO_INDEXED_EXPORTS')
        # A pre-V13 digest anchor has no sequence; it must remain unresolved,
        # not be mistaken for a complete contiguous history.
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref)
            record['cart_evidence_v1']={'a'*32:'b'*64}
            restore_lab._write(ref,record)
        legacy=evidence.inspect_coverage(self.ref,str(self.dest))
        self.assertEqual(legacy['unindexed_anchors'],1)
        self.assertEqual(legacy['tail'],'UNKNOWN')
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.pop('cart_evidence_v1');restore_lab._write(ref,record)
        op=self.add(1)
        self.assertEqual(evidence.export(self.db,1,op)['status'],'EXPORTED')
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref)
            stream=next(iter(record['cart_evidence_coverage_v1'].values()))
            stream['entries']['1']['sha256']='0'*64
            restore_lab._write(ref,record)
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.inspect_coverage(self.ref,str(self.dest))
        with self.assertRaises(fixtures.order_evidence_export.EvidenceError):
            evidence.export(self.db,1,op)

    def test_destination_identity_change_is_rejected(self):
        self.add(1)
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        replacement=self.dest.parent/'replacement'
        replacement.mkdir(mode=0o700)
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.inspect_coverage(self.ref,str(replacement))

    def test_sigkill_after_publication_before_reference_ack_is_recovered(self):
        self.add(1)
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=killed_before_reference_ack,args=(self.db,queue));worker.start()
        try:
            self.assertEqual(queue.get(timeout=15),'evidence-published')
            worker.kill();worker.join(5)
            self.assertEqual(worker.exitcode,-signal.SIGKILL)
            with closing(connect(self.db,mode='ro')) as db:
                self.assertEqual(db.execute('SELECT state FROM cart_evidence_delivery_v1').fetchone()[0],'CLAIMED')
            self.assertEqual(evidence.inspect_coverage(self.ref,str(self.dest))['status'],'NO_INDEXED_EXPORTS')
            self.assertEqual(len(os.listdir(self.dest)),1)
            self.assertEqual(evidence.run_once(self.db,'new-worker',now=111)['status'],'DONE')
            result=evidence.inspect_coverage(self.ref,str(self.dest))
            self.assertEqual(result['status'],'OBSERVED_EXPORTS_VERIFIED')
            self.assertEqual(result['tail'],'UNKNOWN')
            self.assertEqual(len(os.listdir(self.dest)),1)
        finally:
            if worker.is_alive():worker.kill();worker.join(5)
            queue.close()
