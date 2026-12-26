"""Synthetic same-host primary-loss test; no production data or external merchant."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend import cart_lifecycle, cart_edit_journal, cart_reconstruction_evidence as evidence
from backend import commerce, independent_recovery_lab_v8 as fixture, order_evidence_export, order_lifecycle_outbox, restore_lab
from backend.dev_api import connect, initialize


class CartEvidenceRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='twiggy-v12-cart-')
        root=Path(self.tmp.name);self.db=root/'primary.sqlite';self.ref=root/'reference.json';self.backup=root/'backup.sqlite'
        self.dest=root/'destination';self.dest.mkdir(mode=0o700)
        self.env=patch.dict(os.environ,{},clear=False);self.env.start();os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        self.catalog=json.loads(fixture.FIXTURE.read_text())['restaurants']
        initialize(self.db)
        with closing(connect(self.db)) as db,db:
            db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',1000)")
        commerce.setup(self.db,self.catalog)
        restore_lab.initialize(self.db,self.ref);os.environ['TWIGGY_RECOVERY_REFERENCE']=str(self.ref)
        fixture._add(self.db,self.catalog,'synthetic_initial_operation_01','synthetic_initial_workflow_01',0)
        cart_lifecycle.reconcile(self.db,1,'synthetic_initial_operation_01')
        with closing(connect(self.db)) as db,db:
            db.execute("UPDATE cart_settings SET request_allergens='[\"synthetic-private-allergen\"]' WHERE user_id=1")
        self.confirmation=commerce.preview(self.db,1,self.catalog)['confirmation_id']
        restore_lab.backup(self.db,self.ref,self.backup)
        order_evidence_export.configure(self.db,str(self.dest),'local-synthetic')
        evidence.enable(self.db,self.backup)

    def tearDown(self):
        self.env.stop();self.tmp.cleanup()

    def test_actual_primary_loss_reconstructs_add_set_remove_and_stays_blocked(self):
        import hashlib
        actions=[('synthetic_add_operation_02','synthetic_add_workflow_02','add',1,1),
                 ('synthetic_set_operation_03','synthetic_set_workflow_03','set',3,2),
                 ('synthetic_remove_operation_04','synthetic_remove_workflow_04','remove',1,3)]
        exported=[]
        for op,wf,kind,qty,version in actions:
            if kind=='add':
                fixture._add(self.db,self.catalog,op,wf,version);cart_lifecycle.reconcile(self.db,1,op)
            else:
                cart_edit_journal.prepare(self.db,1,op,wf,'d4',qty,kind,version)
                cart_edit_journal.dispatch(self.db,1,op)
                cart_edit_journal.apply(self.db,1,op,wf,'d4',qty,kind,version)
                cart_edit_journal.reconcile(self.db,1,op)
            self.assertEqual(order_lifecycle_outbox.run_once(self.db,'synthetic-worker')['status'],'DONE')
            with closing(connect(self.db,mode='ro')) as db:
                captured=db.execute('SELECT payload FROM cart_reconstruction_evidence_v1 WHERE user_id=1 AND operation_id=?',(op,)).fetchone()
                self.assertIsNotNone(captured)
            name=hashlib.sha256(('cart-evidence-v1:1:'+op).encode()).hexdigest()[:32]+'.json'
            exported.append(self.dest/name)
            raw=exported[-1].read_text()
            self.assertNotIn('synthetic-private-allergen',raw)
            self.assertNotIn('settings_sha256',raw)
            payload=json.loads(raw)['body']
            if kind!='add':self.assertEqual(payload['rows']['edit'][7:9],[None,None])
        # A committed event that has not been exported cannot be inferred.
        fixture._add(self.db,self.catalog,'synthetic_unknown_operation_05','synthetic_unknown_workflow_05',4)
        self.db.unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref)
            record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup))
            restore_lab._write(ref,record)
        restore_lab.resume(self.db,self.ref,self.backup)
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.db,self.ref,exported[1],self.backup)
        for path in exported:
            self.assertEqual(evidence.reconstruct_fenced(self.db,self.ref,path,self.backup)['status'],'RECONSTRUCTED')
        self.assertEqual(evidence.reconstruct_fenced(self.db,self.ref,exported[-1],self.backup)['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT version FROM cart_settings WHERE user_id=1').fetchone()[0],4)
            self.assertEqual(db.execute('SELECT * FROM cart_items WHERE user_id=1').fetchall(),[])
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE operation_id=?',('synthetic_unknown_operation_05',)).fetchone()[0],0)
            self.assertEqual(db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(hashlib.sha256(self.confirmation.encode()).hexdigest(),)).fetchone()[0],1)
        with self.assertRaises(restore_lab.RecoveryBlocked):
            with restore_lab.admission(self.db,self.ref):pass

    def test_destination_tampering_fails_closed(self):
        op='synthetic_add_operation_02';wf='synthetic_add_workflow_02'
        fixture._add(self.db,self.catalog,op,wf,1)
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        path=next(self.dest.iterdir());path.write_bytes(b'{}')
        self.db.unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup));restore_lab._write(ref,record)
        restore_lab.resume(self.db,self.ref,self.backup)
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.db,self.ref,path,self.backup)

    def test_changed_account_restrictions_or_catalog_block_capture_and_mutation(self):
        op='synthetic_add_operation_02';wf='synthetic_add_workflow_02'
        with closing(connect(self.db)) as db,db:
            db.execute("UPDATE users SET allergens='[\"synthetic-new-allergen\"]' WHERE id=1")
        with self.assertRaises(order_evidence_export.EvidenceError):
            fixture._add(self.db,self.catalog,op,wf,1)
        with closing(connect(self.db)) as db,db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE operation_id=?',(op,)).fetchone()[0],0)
            db.execute("UPDATE users SET allergens='[]' WHERE id=1")
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'NOT_COMMITTED')
        with closing(connect(self.db)) as db,db:
            db.execute("UPDATE development_catalog SET source='synthetic-changed' WHERE id=1")
        with self.assertRaises(order_evidence_export.EvidenceError):
            fixture._add(self.db,self.catalog,'synthetic_add_operation_03','synthetic_add_workflow_03',1)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],1)

    def test_reconciled_addition_retries_after_epoch_advance_without_duplicate(self):
        import hashlib
        op='synthetic_add_operation_02';wf='synthetic_add_workflow_02'
        fixture._add(self.db,self.catalog,op,wf,1)
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        identifier=hashlib.sha256(('cart-evidence-v1:1:'+op).encode()).hexdigest()[:32]
        self.db.unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup));restore_lab._write(ref,record)
        restore_lab.resume(self.db,self.ref,self.backup)
        self.assertEqual(evidence.reconstruct_fenced(self.db,self.ref,self.dest/(identifier+'.json'),self.backup)['status'],'RECONSTRUCTED')
        # In this synthetic case only, all known operations were reconciled;
        # the protocol itself does not decide or automatically reopen admission.
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record['state']='READY';restore_lab._write(ref,record)
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'COMMITTED')
        replay=commerce.update_cart(self.db,1,self.catalog,'d4',1,'add',None,None,None,None,False,
                                    expected_cart_version=1,operation_id=op,workflow_id=wf)
        self.assertTrue(replay['operation']['replayed'])
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE operation_id=?',(op,)).fetchone()[0],1)
