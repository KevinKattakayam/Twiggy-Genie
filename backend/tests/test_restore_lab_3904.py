import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from backend import restore_lab as lab


def hold_admission(database,ref,entered,release):
    with lab.admission(database,ref):
        entered.set();release.wait(10)


def prepare_worker(database,ref,backup,done):
    lab.prepare(database,ref,backup);done.set()


class RestoreLabTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.db=self.root/'db.sqlite';self.ref=self.root/'recovery.json';self.copy=self.root/'backup.sqlite'
        with sqlite3.connect(self.db) as db:
            db.execute('CREATE TABLE confirmations(id INTEGER PRIMARY KEY,consumed INTEGER NOT NULL)')
            db.execute('CREATE TABLE cart_proposals(id INTEGER PRIMARY KEY,consumed INTEGER NOT NULL)')
            db.execute('CREATE TABLE operations(id TEXT PRIMARY KEY)')
            db.execute('INSERT INTO confirmations VALUES(1,0)')
            db.execute('INSERT INTO cart_proposals VALUES(1,0)')
        self.initial=lab.initialize(self.db,self.ref)

    def tearDown(self):self.tmp.cleanup()

    def test_restart_and_missing_or_malformed_reference_fail_closed(self):
        with lab.admission(self.db,self.ref) as db:self.assertEqual(db.execute('SELECT count(*) FROM confirmations').fetchone()[0],1)
        with lab.admission(self.db,self.ref):pass
        self.ref.unlink()
        with self.assertRaises(lab.RecoveryBlocked):
            with lab.admission(self.db,self.ref):pass
        with self.assertRaises(lab.RecoveryBlocked):lab.initialize(self.db,self.ref)
        self.ref.write_text('{bad');self.ref.chmod(0o600)
        with self.assertRaises(lab.RecoveryBlocked):
            with lab.admission(self.db,self.ref):pass

    def test_restore_older_backup_invalidates_pending_and_blocks_lost_outcomes(self):
        lab.backup(self.db,self.ref,self.copy)
        with lab.admission(self.db,self.ref) as db,db:db.execute("INSERT INTO operations VALUES('after-backup')")
        prepared=lab.prepare(self.db,self.ref,self.copy)
        self.assertEqual(prepared['epoch'],self.initial['epoch']+1)
        with self.assertRaises(lab.RecoveryBlocked):
            with lab.admission(self.db,self.ref):pass
        result=lab.resume(self.db,self.ref,self.copy)
        self.assertEqual(result['state'],'RECONCILIATION_REQUIRED')
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT epoch FROM restore_lab_identity').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT consumed FROM confirmations').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT consumed FROM cart_proposals').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM operations').fetchone()[0],0)
        # Absence after a restore is not evidence that an operation failed.
        with self.assertRaises(lab.RecoveryBlocked):
            with lab.admission(self.db,self.ref):pass

    def test_interrupted_installation_resumes_and_stays_blocked(self):
        lab.backup(self.db,self.ref,self.copy);lab.prepare(self.db,self.ref,self.copy)
        real=lab._write
        def fail_after_install(path,record):
            if record['state']=='RECONCILIATION_REQUIRED':raise OSError('injected crash')
            return real(path,record)
        with patch.object(lab,'_write',side_effect=fail_after_install):
            with self.assertRaises(OSError):lab.resume(self.db,self.ref,self.copy)
        with self.assertRaises(lab.RecoveryBlocked):
            with lab.admission(self.db,self.ref):pass
        self.assertEqual(json.loads(self.ref.read_text())['state'],'RESTORE_IN_PROGRESS')
        self.assertEqual(lab.resume(self.db,self.ref,self.copy)['state'],'RECONCILIATION_REQUIRED')

    def test_mismatch_and_changed_backup_fail_closed(self):
        lab.backup(self.db,self.ref,self.copy)
        with sqlite3.connect(self.db) as db:db.execute('UPDATE restore_lab_identity SET epoch=99')
        with self.assertRaises(lab.RecoveryBlocked):
            with lab.admission(self.db,self.ref):pass
        with sqlite3.connect(self.db) as db:db.execute('UPDATE restore_lab_identity SET epoch=0')
        lab.prepare(self.db,self.ref,self.copy)
        with sqlite3.connect(self.copy) as db:db.execute("INSERT INTO operations VALUES('altered')")
        with self.assertRaises(lab.RecoveryBlocked):lab.resume(self.db,self.ref,self.copy)

    def test_separate_process_admission_blocks_restore_preparation(self):
        lab.backup(self.db,self.ref,self.copy)
        entered=multiprocessing.Event();release=multiprocessing.Event();done=multiprocessing.Event()
        holder=multiprocessing.Process(target=hold_admission,args=(self.db,self.ref,entered,release))
        holder.start();self.assertTrue(entered.wait(5))
        restorer=multiprocessing.Process(target=prepare_worker,args=(self.db,self.ref,self.copy,done));restorer.start()
        self.assertFalse(done.wait(.2));release.set()
        holder.join(10);restorer.join(10)
        self.assertEqual((holder.exitcode,restorer.exitcode),(0,0));self.assertTrue(done.is_set())
