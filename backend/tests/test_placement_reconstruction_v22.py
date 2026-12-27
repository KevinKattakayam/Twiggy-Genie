"""Bounded same-host loss simulation; no independent DR claim."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from backend import commerce, evidence_auth_v14 as auth, order_evidence_export, placement_reconstruction_evidence as evidence, restore_lab
from backend.dev_api import connect
from backend.tests import test_proposal_outcomes_38 as fixture


class PlacementReconstructionTest(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{},clear=False);self.env.start();os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        fixture.ProposalOutcomeTest.setUp(self)
        with connect(self.path) as db:db.execute('UPDATE cart_settings SET max_eta_minutes=NULL WHERE user_id=1')
        root=Path(self.tmp.name);self.ref=root/'reference.json';self.backup=root/'backup.sqlite'
        self.dest=root/'evidence';self.dest.mkdir(mode=0o700);self.keys=root/'keys';self.keys.mkdir(mode=0o700)
        restore_lab.initialize(self.path,self.ref);os.environ['TWIGGY_RECOVERY_REFERENCE']=str(self.ref)
        commerce.update_cart(self.path,1,fixture.FIXTURE,'d4',1,'add',None,None,None,None,False)
        self.confirmation=commerce.preview(self.path,1,fixture.FIXTURE)['confirmation_id']
        self.digest=sha256(self.confirmation.encode()).hexdigest()
        commerce.update_cart(self.path,2,fixture.FIXTURE,'d1',1,'add',None,None,None,None,False)
        self.other_confirmation=commerce.preview(self.path,2,fixture.FIXTURE)['confirmation_id']
        restore_lab.backup(self.path,self.ref,self.backup)
        order_evidence_export.configure(self.path,str(self.dest),'placement-synthetic')
        auth.configure(self.ref,str(self.keys),'placement-producer',evidence_directory=str(self.dest))
        os.environ['TWIGGY_EVIDENCE_KEY_DIRECTORY']=str(self.keys)
        self.assertEqual(evidence.enable(self.path,str(self.backup),str(self.ref),str(self.keys))['status'],'ENABLED')

    def tearDown(self):
        self.env.stop();fixture.ProposalOutcomeTest.tearDown(self)

    def captured(self):
        order=commerce.place(self.path,1,fixture.FIXTURE,self.confirmation)
        value=evidence.export(self.path,1,self.digest,str(self.ref),str(self.keys))
        self.assertEqual(value['status'],'EXPORTED')
        return order,self.dest/(value['evidence_id']+'.json')

    def restore(self):
        Path(self.path).unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref);record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup));restore_lab._write(ref,record)
        restore_lab.resume(self.path,self.ref,self.backup)

    def test_placement_reconstructed_without_checkout_replay(self):
        order,path=self.captured();raw=path.read_text()
        self.assertNotIn(self.confirmation,raw);self.assertNotIn('snapshot',raw)
        self.restore()
        with patch.object(commerce,'place',side_effect=AssertionError('must not replay checkout')):
            result=evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
            self.assertEqual(result['status'],'RECONSTRUCTED');self.assertEqual(result['admission'],'BLOCKED')
            self.assertEqual(evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT id FROM orders WHERE confirmation_hash=?',(self.digest,)).fetchone(),(order['order_id'],))
            self.assertEqual(db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(self.digest,)).fetchone(),(1,))
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items WHERE user_id=1').fetchone()[0],0)
            self.assertEqual(db.execute("SELECT state,last_error FROM order_lifecycle_outbox_v1 WHERE order_id=? AND sequence=1",(order['order_id'],)).fetchone(),('DEAD','RECOVERY_DELIVERY_UNKNOWN'))
        with self.assertRaises(restore_lab.RecoveryBlocked):
            with connect(self.path):pass

    def test_tampering_is_rejected_without_partial_effects(self):
        order,path=self.captured();body=json.loads(path.read_text());body['body']['order_id']='forged';path.write_text(json.dumps(body));os.chmod(path,0o600)
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(order['order_id'],)).fetchone())
            self.assertEqual(db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(self.digest,)).fetchone(),(1,))

    def test_uncovered_placement_is_not_blocked_and_records_gap(self):
        # A fresh preview after backup is valid commerce, but not reconstructable
        # from that backup. It must not silently make later evidence complete.
        token=commerce.preview(self.path,1,fixture.FIXTURE)['confirmation_id']
        result=commerce.place(self.path,1,fixture.FIXTURE,token)
        gap=evidence.export(self.path,1,sha256(token.encode()).hexdigest(),str(self.ref),str(self.keys))
        self.assertEqual((gap['status'],gap['tail']),('GAP_RECORDED','UNKNOWN'))
        path=self.dest/(gap['evidence_id']+'.json');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.path)) as db:self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(result['order_id'],)).fetchone())

    def test_modified_signature_and_changed_restored_cart_are_rejected(self):
        order,path=self.captured();self.restore()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE cart_items SET quantity=2 WHERE user_id=1');db.commit()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(order['order_id'],)).fetchone())
            db.execute('UPDATE cart_items SET quantity=1 WHERE user_id=1');db.commit()
        signature=next(self.dest.glob('*.signature.json'));data=json.loads(signature.read_text())
        data['signature']='0'*128;signature.write_text(json.dumps(data));os.chmod(signature,0o600)
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),path,str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.path)) as db:self.assertFalse(db.execute('SELECT 1 FROM orders WHERE id=?',(order['order_id'],)).fetchone())

    def test_cross_owner_cannot_export(self):
        commerce.place(self.path,1,fixture.FIXTURE,self.confirmation)
        with self.assertRaises(order_evidence_export.EvidenceError):evidence.export(self.path,2,self.digest,str(self.ref),str(self.keys))

    def test_changed_backup_rejects_placement_without_partial_effects(self):
        with closing(sqlite3.connect(self.backup)) as db:
            db.execute('UPDATE users SET budget=budget+1 WHERE id=1');db.commit()
        with self.assertRaises(order_evidence_export.EvidenceError):commerce.place(self.path,1,fixture.FIXTURE,self.confirmation)
        with closing(connect(self.path)) as db:
            self.assertFalse(db.execute('SELECT 1 FROM orders WHERE confirmation_hash=?',(self.digest,)).fetchone())
            self.assertEqual(db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(self.digest,)).fetchone(),(0,))
            self.assertEqual(db.execute('SELECT count(*) FROM placement_reconstruction_evidence_v1').fetchone(),(0,))

    def test_ordered_reconstruction_requires_prior_signed_evidence(self):
        _,first=self.captured()
        other=commerce.place(self.path,2,fixture.FIXTURE,self.other_confirmation)
        value=evidence.export(self.path,2,sha256(self.other_confirmation.encode()).hexdigest(),str(self.ref),str(self.keys))
        second=self.dest/(value['evidence_id']+'.json');self.assertEqual(value['sequence'],2)
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),second,str(self.backup),str(self.keys))
        self.assertEqual(evidence.reconstruct_fenced(self.path,str(self.ref),first,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        self.assertEqual(evidence.reconstruct_fenced(self.path,str(self.ref),second,str(self.backup),str(self.keys))['status'],'RECONSTRUCTED')
        with closing(sqlite3.connect(self.path)) as db:self.assertEqual(db.execute('SELECT user_id FROM orders WHERE id=?',(other['order_id'],)).fetchone(),(2,))

    def test_anchored_gap_blocks_later_reconstruction(self):
        token=commerce.preview(self.path,1,fixture.FIXTURE)['confirmation_id']
        commerce.place(self.path,1,fixture.FIXTURE,token)
        self.assertEqual(evidence.export(self.path,1,sha256(token.encode()).hexdigest(),str(self.ref),str(self.keys))['status'],'GAP_RECORDED')
        commerce.place(self.path,2,fixture.FIXTURE,self.other_confirmation)
        value=evidence.export(self.path,2,sha256(self.other_confirmation.encode()).hexdigest(),str(self.ref),str(self.keys))
        second=self.dest/(value['evidence_id']+'.json');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):evidence.reconstruct_fenced(self.path,str(self.ref),second,str(self.backup),str(self.keys))


if __name__=='__main__':unittest.main()
