"""Order evidence export tests use disposable local storage, not independent DR."""
import multiprocessing
import os
import signal
import sqlite3
import tempfile
import time
import unittest
from backend import order_evidence_export as evidence, order_lifecycle_outbox as outbox
from backend.dev_api import connect
from backend.tests import test_order_lifecycle_outbox_v9 as fixtures


def worker_after_export(path, queue):
    claim = outbox.claim(path,'old',now=100,lease_seconds=10)
    outbox.deliver_local(path,claim['event_id'],'old',claim['fence'],now=101)
    evidence.export_claimed(path,claim['event_id'],'old',claim['fence'],now=102)
    queue.put(claim)
    time.sleep(30)


def worker_after_publication(path, queue):
    from unittest.mock import patch
    claim = outbox.claim(path,'old',now=100,lease_seconds=10)
    outbox.deliver_local(path,claim['event_id'],'old',claim['fence'],now=101)
    original = evidence._write
    def pause_after_write(*args):
        original(*args)
        queue.put(claim)
        time.sleep(30)
    with patch.object(evidence,'_write',pause_after_write):
        evidence.export_claimed(path,claim['event_id'],'old',claim['fence'],now=102)


class OrderEvidenceTest(unittest.TestCase):
    setUpBase = fixtures.OrderLifecycleOutboxTest.setUp
    tearDownBase = fixtures.OrderLifecycleOutboxTest.tearDown
    update = fixtures.OrderLifecycleOutboxTest.update
    sync_catalog = fixtures.OrderLifecycleOutboxTest.sync_catalog
    preview = fixtures.OrderLifecycleOutboxTest.preview
    place = fixtures.OrderLifecycleOutboxTest.place

    def setUp(self):
        self.setUpBase()
        self.dest = tempfile.TemporaryDirectory()
        self.directory = self.dest.name
        os.chmod(self.directory,0o700)

    def tearDown(self):
        self.dest.cleanup()
        self.tearDownBase()

    def enable(self):
        return evidence.configure(self.db,self.directory,'synthetic-local')

    def test_worker_exports_only_minimal_unsigned_reference_and_acknowledges(self):
        self.assertEqual(self.enable()['prior_completed'],0)
        self.assertEqual(outbox.run_once(self.db,'worker')['status'],'DONE')
        names=os.listdir(self.directory)
        self.assertEqual(len(names),1)
        with open(os.path.join(self.directory,names[0]),'rb') as file:
            data=file.read()
        self.assertIn(b'"authenticity":"UNSIGNED"',data)
        self.assertNotIn(b'allergen',data.lower())
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM order_evidence_export_acks_v1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT state FROM order_lifecycle_outbox_v1').fetchone()[0],'DONE')

    def test_enable_after_claim_blocks_old_ack_and_trigger_blocks_bypass(self):
        claim=outbox.claim(self.db,'old',now=100)
        outbox.deliver_local(self.db,claim['event_id'],'old',claim['fence'],now=101)
        self.enable()
        with self.assertRaises(evidence.EvidenceError):
            outbox.acknowledge(self.db,claim['event_id'],'old',claim['fence'],now=102)
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.db) as db:
                db.execute("UPDATE order_lifecycle_outbox_v1 SET state='DONE' WHERE event_id=?",(claim['event_id'],))
        evidence.export_claimed(self.db,claim['event_id'],'old',claim['fence'],now=103)
        self.assertEqual(outbox.acknowledge(self.db,claim['event_id'],'old',claim['fence'],now=104)['status'],'DONE')
        with self.assertRaises(evidence.EvidenceError):
            evidence.configure(self.db,self.directory,'different-domain')

    def test_tampering_or_missing_destination_fails_closed(self):
        self.enable()
        claim=outbox.claim(self.db,'old',now=100)
        outbox.deliver_local(self.db,claim['event_id'],'old',claim['fence'],now=101)
        evidence.export_claimed(self.db,claim['event_id'],'old',claim['fence'],now=102)
        with open(os.path.join(self.directory,claim['event_id']+'.json'),'wb') as f:f.write(b'altered')
        with self.assertRaises(evidence.EvidenceError):
            outbox.acknowledge(self.db,claim['event_id'],'old',claim['fence'],now=103)
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM order_lifecycle_outbox_v1').fetchone()[0],'CLAIMED')

    def test_real_worker_sigkill_after_export_before_ack(self):
        self.enable()
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        process=ctx.Process(target=worker_after_export,args=(self.db,queue));process.start()
        try:
            old=queue.get(timeout=15)
            process.kill();process.join(5)
            self.assertEqual(process.exitcode,-signal.SIGKILL)
            new=outbox.claim(self.db,'new',now=111)
            self.assertGreater(new['fence'],old['fence'])
            with self.assertRaises(outbox.Conflict):
                evidence.export_claimed(self.db,old['event_id'],'old',old['fence'],now=112)
            outbox.deliver_local(self.db,new['event_id'],'new',new['fence'],now=112)
            evidence.export_claimed(self.db,new['event_id'],'new',new['fence'],now=113)
            outbox.acknowledge(self.db,new['event_id'],'new',new['fence'],now=114)
            self.assertEqual(len(os.listdir(self.directory)),1)
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM order_evidence_export_acks_v1').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],1)
        finally:
            if process.is_alive():process.kill();process.join(5)
            queue.close()

    def test_real_worker_sigkill_after_publication_before_export_ack(self):
        self.enable()
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        process=ctx.Process(target=worker_after_publication,args=(self.db,queue));process.start()
        try:
            old=queue.get(timeout=15)
            process.kill();process.join(5)
            self.assertEqual(process.exitcode,-signal.SIGKILL)
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM order_evidence_export_acks_v1').fetchone()[0],0)
            new=outbox.claim(self.db,'new',now=111)
            self.assertGreater(new['fence'],old['fence'])
            outbox.deliver_local(self.db,new['event_id'],'new',new['fence'],now=112)
            evidence.export_claimed(self.db,new['event_id'],'new',new['fence'],now=113)
            outbox.acknowledge(self.db,new['event_id'],'new',new['fence'],now=114)
            self.assertEqual(len(os.listdir(self.directory)),1)
            with connect(self.db) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM order_evidence_export_acks_v1').fetchone()[0],1)
        finally:
            if process.is_alive():process.kill();process.join(5)
            queue.close()

    def test_unavailable_destination_retries_and_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as parent:
            link=os.path.join(parent,'link');os.symlink(self.directory,link)
            with self.assertRaises(OSError):evidence.configure(self.db,link,'synthetic')
        self.enable()
        os.chmod(self.directory,0o755)
        self.assertEqual(outbox.run_once(self.db,'worker')['status'],'RETRY')
        with connect(self.db) as db:
            self.assertEqual(db.execute('SELECT state FROM order_lifecycle_outbox_v1').fetchone()[0],'RETRY')
