"""Synthetic cross-stream order verification; global completeness is unknown."""
import json,os,sqlite3,unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from backend import commerce,group_fractional_checkout as checkout,ordered_reconstruction as ordered
from backend import placement_reconstruction_evidence as placement,group_checkout_reconstruction as group_evidence,restore_lab
from backend.tests import test_group_checkout_reconstruction_v27 as fixtures
from backend.tests import test_group_checkout_v7 as group_fixture
from backend.tests.test_commerce import FIXTURE


class OrderedRecoveryTests(unittest.TestCase):
    setUp=fixtures.GroupReconstructionTests.setUp
    tearDown=fixtures.GroupReconstructionTests.tearDown
    restore=fixtures.GroupReconstructionTests.restore

    def enable(self):
        placement.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        result=ordered.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        self.assertEqual(result['status'],'ENABLED')

    def captured(self):
        self.enable()
        first=commerce.place(self.db,4,FIXTURE,self.individual_confirmation)
        first_source=placement.export(self.db,4,sha256(self.individual_confirmation.encode()).hexdigest(),str(self.ref),str(self.keys))
        second=checkout.approve(self.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,self.gid,self.draft['checkout_id'],'order')
        second_source=group_evidence.export(self.db,1,self.gid,self.draft['checkout_id'],str(self.ref),str(self.keys))
        self.assertEqual(first_source['status'],'EXPORTED');self.assertEqual(second_source['status'],'EXPORTED')
        first_order=ordered.export(self.db,1,str(self.ref),str(self.keys));second_order=ordered.export(self.db,2,str(self.ref),str(self.keys))
        return first,second,self.dest/(first_order['evidence_id']+'.json'),self.dest/(second_order['evidence_id']+'.json')

    def test_independent_placement_then_group_checkout_in_captured_order(self):
        first,second,one,two=self.captured();self.restore()
        with patch.object(commerce,'place',side_effect=AssertionError('must not replay placement')),patch.object(checkout,'approve',side_effect=AssertionError('must not replay checkout')):
            with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),two,str(self.backup),str(self.keys))
            self.assertEqual(ordered.reconstruct_fenced(self.db,str(self.ref),one,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
            result=ordered.reconstruct_fenced(self.db,str(self.ref),two,str(self.backup),str(self.keys))
            self.assertEqual((result['status'],result['admission'],result['tail']),('RECONSTRUCTED','BLOCKED','UNKNOWN'))
            self.assertEqual(ordered.reconstruct_fenced(self.db,str(self.ref),two,str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id IN (?,?)',(first['order_id'],second['order_id'])).fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_applied_v1').fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM order_lifecycle_outbox_v1 WHERE state='DEAD' AND last_error='RECOVERY_DELIVERY_UNKNOWN'").fetchone()[0],2)
        with self.assertRaises(restore_lab.RecoveryBlocked):
            from backend.dev_api import connect
            with connect(self.db):pass

    def test_changed_ordered_envelope_rejected_without_effect(self):
        first,second,one,two=self.captured();self.restore()
        payload=json.loads(one.read_text());payload['body']['sequence']=2;one.write_text(json.dumps(payload));os.chmod(one,0o600)
        with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),one,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id IN (?,?)',(first['order_id'],second['order_id'])).fetchone()[0],0)

    def test_rollback_cannot_leave_ordered_or_source_evidence(self):
        self.enable();real=ordered.capture
        def fail_after_capture(*args,**kwargs):
            real(*args,**kwargs);raise RuntimeError('synthetic transaction interruption')
        with patch.object(ordered,'capture',side_effect=fail_after_capture):
            with self.assertRaises(RuntimeError):commerce.place(self.db,4,FIXTURE,self.individual_confirmation)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_journal_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM placement_reconstruction_evidence_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=4').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(sha256(self.individual_confirmation.encode()).hexdigest(),)).fetchone()[0],0)

    def test_changed_signature_and_backup_are_rejected(self):
        first,second,one,two=self.captured();self.restore()
        wrong=self.backup.with_name('ordered-wrong.sqlite');wrong.write_bytes(self.backup.read_bytes()+b'x')
        with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),one,str(wrong),str(self.keys))
        signature=next(self.dest.glob(one.stem+'.*.signature.json'));payload=json.loads(signature.read_text())
        payload['signature']='0'*128;signature.write_text(json.dumps(payload));os.chmod(signature,0o600)
        with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),one,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id IN (?,?)',(first['order_id'],second['order_id'])).fetchone()[0],0)

    def test_gap_in_selected_stream_blocks_later_ordered_recovery(self):
        self.enable()
        from backend import collaborative_groups as groups
        state=groups.inspect(self.db,1,self.gid,bearer_digest=self.digests[1])
        fresh=checkout.preview(self.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,self.gid,state['revision'])
        checkout.approve(self.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,self.gid,fresh['checkout_id'],'order')
        gap=group_evidence.export(self.db,1,self.gid,fresh['checkout_id'],str(self.ref),str(self.keys));self.assertEqual(gap['status'],'GAP_RECORDED')
        first=ordered.export(self.db,1,str(self.ref),str(self.keys));self.assertEqual(first['status'],'GAP_RECORDED')
        placed=commerce.place(self.db,4,FIXTURE,self.individual_confirmation)
        placement.export(self.db,4,sha256(self.individual_confirmation.encode()).hexdigest(),str(self.ref),str(self.keys))
        second=ordered.export(self.db,2,str(self.ref),str(self.keys));path=self.dest/(second['evidence_id']+'.json');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(placed['order_id'],)).fetchone())

    def test_changed_source_evidence_is_rejected_before_reconstruction(self):
        first,second,one,two=self.captured();body=json.loads(one.read_text())['body']
        source=self.dest/(body['source_id']+'.json');data=json.loads(source.read_text());data['body']['order_id']='forged-source-order';source.write_text(json.dumps(data));os.chmod(source,0o600)
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),one,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id IN (?,?)',(first['order_id'],second['order_id'])).fetchone()[0],0)

    def test_interruption_after_effect_reconciles_without_replay(self):
        first,second,one,two=self.captured();self.restore();real=ordered._dispatch
        def interrupted(*args,**kwargs):
            real(*args,**kwargs);raise RuntimeError('synthetic interruption after committed reconstruction')
        with patch.object(ordered,'_dispatch',side_effect=interrupted):
            with self.assertRaises(RuntimeError):ordered.reconstruct_fenced(self.db,str(self.ref),one,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id=?',(first['order_id'],)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_applied_v1').fetchone()[0],0)
        with patch.object(commerce,'place',side_effect=AssertionError('must not replay placement')):
            self.assertEqual(ordered.reconstruct_fenced(self.db,str(self.ref),one,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
            self.assertEqual(ordered.reconstruct_fenced(self.db,str(self.ref),two,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')

    def test_enrollment_rejects_source_effects_after_backup(self):
        placement.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        commerce.place(self.db,4,FIXTURE,self.individual_confirmation)
        from backend import order_evidence_export
        with self.assertRaises(order_evidence_export.EvidenceError):ordered.enable(self.db,str(self.backup),str(self.ref),str(self.keys))

    def test_export_rejects_modified_source_before_signing(self):
        from backend import order_evidence_export
        self.enable();commerce.place(self.db,4,FIXTURE,self.individual_confirmation)
        with closing(sqlite3.connect(self.db)) as db,db:
            row=db.execute('SELECT sequence,payload FROM placement_reconstruction_evidence_v1').fetchone()
            body=json.loads(row[1]);body['order_id']='forged-before-signing'
            db.execute('UPDATE placement_reconstruction_evidence_v1 SET payload=? WHERE sequence=?',(json.dumps(body),row[0]))
        with self.assertRaises(order_evidence_export.EvidenceError):ordered.export(self.db,1,str(self.ref),str(self.keys))
