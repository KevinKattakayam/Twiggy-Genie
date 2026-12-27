"""Same-host synthetic loss; not a claim of independent disaster recovery."""
from contextlib import closing
import json
import os
import time
from hashlib import sha256
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from backend import cancellation_reconstruction_evidence as evidence, evidence_auth_v14 as auth
from backend import commerce, durable_provider_attempts, workflow_lease, order_cancel_journal as journal, order_evidence_export, restore_lab
from backend.dev_api import connect
from backend.tests import test_order_cancel_journal_v7 as fixture

WORKFLOW='evidence_recovery_workflow_01';WORKER='evidence_recovery_worker_01'

class CancellationReconstructionTest(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{},clear=False);self.env.start();os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        fixture.CancellationJournalTest.setUp(self)
        commerce.update_cart(self.path,1,fixture.fixture.FIXTURE,'d4',1,'add',None,None,None,None,False)
        confirmation=commerce.preview(self.path,1,fixture.fixture.FIXTURE)['confirmation_id']
        self.second_order=commerce.place(self.path,1,fixture.fixture.FIXTURE,confirmation)['order_id']
        root=Path(self.tmp.name);self.ref=root/'reference.json';self.backup=root/'backup.sqlite'
        self.dest=root/'evidence';self.dest.mkdir(mode=0o700);self.keys=root/'keys';self.keys.mkdir(mode=0o700)
        restore_lab.initialize(self.path,self.ref);os.environ['TWIGGY_RECOVERY_REFERENCE']=str(self.ref)
        restore_lab.backup(self.path,self.ref,self.backup)
        order_evidence_export.configure(self.path,str(self.dest),'synthetic-local')
        auth.configure(self.ref,str(self.keys),'synthetic-producer',evidence_directory=str(self.dest))
        os.environ['TWIGGY_EVIDENCE_KEY_DIRECTORY']=str(self.keys)
        self.assertEqual(evidence.enable(self.path,str(self.backup),str(self.ref),str(self.keys))['status'],'ENABLED')
        with closing(connect(self.path)) as db:binding=db.recovery_binding
        durable_provider_attempts.create(self.path,WORKFLOW,1,fixture.SESSION,binding,time.time()+120,1,None)
        fence=workflow_lease.acquire(self.path,WORKFLOW,1,fixture.SESSION,binding,WORKER,seconds=120)
        self.lease=(sha256(WORKER.encode()).hexdigest(),fence)

    def tearDown(self):
        self.env.stop();fixture.CancellationJournalTest.tearDown(self)

    def capture(self):
        self.prepare()
        result=journal.apply(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order)
        self.assertEqual(result['state'],'CANCELLED')
        value=evidence.export(self.path,1,'synthetic_cancel_operation_01',str(self.ref),str(self.keys))
        return self.dest/(value['evidence_id']+'.json')

    def prepare(self):
        journal.prepare(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order,fixture.SESSION,fixture.BEARER,self.lease)
        journal.dispatch(self.path,1,'synthetic_cancel_operation_01')

    def restore(self):
        Path(self.path).unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup));restore_lab._write(ref,record)
        restore_lab.resume(self.path,self.ref,self.backup)

    def test_committed_cancellation_reconstructed_without_replay(self):
        path=self.capture();raw=path.read_text()
        self.assertNotIn('synthetic-bearer-credential',raw);self.assertNotIn('snapshot',raw)
        self.restore()
        with patch.object(journal,'apply',side_effect=AssertionError('must not replay customer request')):
            value=evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
            self.assertEqual(value,{'status':'RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN'})
            self.assertEqual(evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertIsNotNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.order,)).fetchone()[0])
            row=db.execute('SELECT state,worker_digest,bearer_digest FROM order_cancellation_operations_v1').fetchone()
            self.assertEqual(row,('COMMITTED','recovered-no-worker-authority','recovered-no-bearer-authority'))
            event=db.execute('SELECT event_id,state,last_error FROM order_lifecycle_outbox_v1 WHERE order_id=? AND sequence=2',(self.order,)).fetchone()
            self.assertEqual(event,(json.loads(raw)['body']['event_id'],'DEAD','RECOVERY_DELIVERY_UNKNOWN'))
        with self.assertRaises(restore_lab.RecoveryBlocked):
            with connect(self.path):pass

    def test_modified_signature_and_backup_block_restore(self):
        path=self.capture();sidecar=next(self.dest.glob('*.signature.json'))
        signature=json.loads(sidecar.read_text());signature['signature']='0'*128
        sidecar.write_text(json.dumps(signature));os.chmod(sidecar,0o600)
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.path)) as db:self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.order,)).fetchone()[0])

    def test_changed_backup_order_rolls_back_cancellation(self):
        with closing(connect(self.path)) as db,db:db.execute('UPDATE orders SET snapshot=? WHERE id=?',('{}',self.order))
        self.prepare()
        with self.assertRaises(order_evidence_export.EvidenceError):journal.apply(self.path,1,'synthetic_cancel_operation_01',WORKFLOW,self.order)
        with closing(connect(self.path)) as db:
            self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.order,)).fetchone()[0])
            self.assertEqual(db.execute('SELECT count(*) FROM cancel_reconstruction_evidence_v1').fetchone()[0],0)

    def test_post_backup_order_cancels_but_creates_signed_coverage_gap(self):
        commerce.update_cart(self.path,1,fixture.fixture.FIXTURE,'d4',1,'add',None,None,None,None,False)
        confirmation=commerce.preview(self.path,1,fixture.fixture.FIXTURE)['confirmation_id']
        new_order=commerce.place(self.path,1,fixture.fixture.FIXTURE,confirmation)['order_id']
        operation='post_backup_cancel_operation_01'
        journal.prepare(self.path,1,operation,WORKFLOW,new_order,fixture.SESSION,fixture.BEARER,self.lease)
        journal.dispatch(self.path,1,operation)
        self.assertEqual(journal.apply(self.path,1,operation,WORKFLOW,new_order)['state'],'CANCELLED')
        gap=evidence.export(self.path,1,operation,str(self.ref),str(self.keys))
        self.assertEqual((gap['status'],gap['sequence'],gap['tail']),('GAP_RECORDED',1,'UNKNOWN'))
        self.assertEqual(evidence.export(self.path,1,operation,str(self.ref),str(self.keys)),gap)
        payload=json.loads((self.dest/(gap['evidence_id']+'.json')).read_text())
        self.assertEqual(payload['body']['coverage'],'ORDER_ABSENT_FROM_BACKUP')
        self.assertTrue(list(self.dest.glob(gap['evidence_id']+'.*.signature.json')))
        self.assertEqual(journal.reconcile(self.path,1,operation)['status'],'COMMITTED')
        # A later reconstructable cancellation must not bridge this gap.
        review=self.capture()
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.path,str(self.ref),review,str(self.backup),str(self.keys))

    def test_order_owner_mismatch_is_not_mistaken_for_post_backup_order(self):
        token='independent-second-owner-token';session='independent-second-owner-session'
        workflow='independent-second-owner-workflow';worker='independent-second-owner-worker'
        with closing(connect(self.path)) as db,db:
            db.execute('UPDATE orders SET user_id=2 WHERE id=?',(self.order,))
            db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,2)',(sha256(token.encode()).hexdigest(),))
            binding=db.recovery_binding
        durable_provider_attempts.create(self.path,workflow,2,session,binding,time.time()+120,1,None)
        fence=workflow_lease.acquire(self.path,workflow,2,session,binding,worker,seconds=120)
        operation='owner_mismatch_operation_01'
        journal.prepare(self.path,2,operation,workflow,self.order,session,token,(sha256(worker.encode()).hexdigest(),fence))
        journal.dispatch(self.path,2,operation)
        with self.assertRaises(order_evidence_export.EvidenceError):journal.apply(self.path,2,operation,workflow,self.order)
        with closing(connect(self.path)) as db:
            self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.order,)).fetchone()[0])
            self.assertEqual(db.execute('SELECT count(*) FROM cancel_reconstruction_evidence_v1').fetchone()[0],0)

    def test_missing_interior_evidence_blocks_later_reconstruction(self):
        first=self.capture()
        operation='synthetic_cancel_operation_02'
        journal.prepare(self.path,1,operation,WORKFLOW,self.second_order,fixture.SESSION,fixture.BEARER,self.lease)
        journal.dispatch(self.path,1,operation)
        journal.apply(self.path,1,operation,WORKFLOW,self.second_order)
        exported=evidence.export(self.path,1,operation,str(self.ref),str(self.keys))
        second=self.dest/(exported['evidence_id']+'.json')
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.path,str(self.ref),second,str(self.backup),str(self.keys))
        self.assertEqual(evidence.reconstruct_fenced(self.path,str(self.ref),first,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE order_cancellation_operations_v1 SET state='NOT_COMMITTED' WHERE operation_id='synthetic_cancel_operation_01'");db.commit()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.path,str(self.ref),second,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.path)) as db:db.execute("UPDATE order_cancellation_operations_v1 SET state='COMMITTED' WHERE operation_id='synthetic_cancel_operation_01'");db.commit()
        self.assertEqual(evidence.reconstruct_fenced(self.path,str(self.ref),second,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')

if __name__=='__main__':unittest.main()
