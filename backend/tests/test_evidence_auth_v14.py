"""Synthetic signed cart evidence, key rotation and real worker interruption."""
from contextlib import closing
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

from backend import cart_lifecycle, cart_reconstruction_evidence as evidence, evidence_auth_v14 as auth
from backend import order_lifecycle_outbox, restore_lab
from backend.dev_api import connect
from backend.tests import test_cart_reconstruction_evidence_v12 as fixtures


def killed_before_signed_reference(path,queue):
    from unittest.mock import patch
    original=restore_lab._write
    def pause(ref,record):
        policy=record.get('cart_evidence_auth_v1') or {}
        if policy.get('signatures'):
            queue.put('signature-published')
            time.sleep(30)
        return original(ref,record)
    with patch.object(restore_lab,'_write',pause):
        evidence.run_once(path,'old-worker',now=100,lease_seconds=10)


class AuthenticatedEvidenceTest(unittest.TestCase):
    setUp=fixtures.CartEvidenceRecoveryTest.setUp
    tearDown=fixtures.CartEvidenceRecoveryTest.tearDown

    def enable(self):
        self.keys=self.dest.parent/'trusted-keys';self.keys.mkdir(mode=0o700)
        result=auth.configure(self.ref,str(self.keys),'synthetic-producer',evidence_directory=str(self.dest))
        os.environ['TWIGGY_EVIDENCE_KEY_DIRECTORY']=str(self.keys)
        return result

    def test_configuration_rejects_overlapping_and_source_directories(self):
        with self.assertRaises(auth.AuthenticationError):
            auth.configure(self.ref,str(self.dest),'synthetic-producer',evidence_directory=str(self.dest))
        nested=self.dest/'keys';nested.mkdir(mode=0o700)
        with self.assertRaises(auth.AuthenticationError):
            auth.configure(self.ref,str(nested),'synthetic-producer',evidence_directory=str(self.dest))
        self.assertEqual(list(nested.iterdir()),[])
        source=Path(auth.__file__).resolve().parent.parent
        with self.assertRaises(auth.AuthenticationError):
            auth.configure(self.ref,str(source),'synthetic-producer',evidence_directory=str(self.dest))

    def test_cart_publication_rejects_destination_replaced_by_key_directory(self):
        self.enable();op=self.add(1)
        info=self.keys.stat()
        with closing(connect(self.db)) as db,db:
            db.execute('UPDATE order_evidence_policy_v1 SET directory=?,directory_device=?,directory_inode=?',
                       (str(self.keys),info.st_dev,info.st_ino))
        before=sorted(p.name for p in self.keys.iterdir())
        with self.assertRaises(auth.AuthenticationError):
            evidence.export(self.db,1,op)
        self.assertEqual(sorted(p.name for p in self.keys.iterdir()),before)

    def add(self,index):
        op='synthetic_auth_operation_%02d'%index;wf='synthetic_auth_workflow_%02d'%index
        fixtures.fixture._add(self.db,self.catalog,op,wf,index)
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'COMMITTED')
        return op

    def restore(self):
        self.db.unlink()
        with restore_lab._lock(self.ref,True) as ref:
            record=restore_lab._read(ref)
            record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=restore_lab._hash(self.backup))
            restore_lab._write(ref,record)
        restore_lab.resume(self.db,self.ref,self.backup)

    def filename(self,op):
        return hashlib.sha256(('cart-evidence-v1:1:'+op).encode()).hexdigest()[:32]+'.json'

    def test_signed_exports_rotate_and_reconstruct_without_replay(self):
        first=self.enable();op1=self.add(1)
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        second=auth.rotate(self.ref,str(self.keys));self.assertNotEqual(first['key_id'],second['key_id'])
        op2=self.add(2);self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        # Historical verification uses the public key, not the retired private key.
        (self.keys/(first['key_id']+'.private')).unlink()
        result=evidence.inspect_coverage(self.ref,str(self.dest),key_directory=str(self.keys),require_authenticated=True)
        self.assertEqual((result['status'],result['authenticity'],result['authenticated_exports']),
                         ('OBSERVED_EXPORTS_VERIFIED','ED25519_VERIFIED',2))
        self.assertEqual(result['tail'],'UNKNOWN')
        self.restore()
        for op in (op1,op2):
            result=evidence.reconstruct_fenced(self.db,self.ref,self.dest/self.filename(op),self.backup,
                                               key_directory=str(self.keys),require_authenticated=True)
            self.assertEqual((result['status'],result['authenticity'],result['admission']),
                             ('RECONSTRUCTED','ED25519_VERIFIED','BLOCKED'))
        # Normal admission stays closed until an authorized recovery protocol finishes.
        with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db,mode='ro')

    def test_modified_signature_fails_closed_and_no_downgrade(self):
        self.enable();op=self.add(1)
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        sidecar=next(self.dest.glob('*.signature.json'))
        signed=json.loads(sidecar.read_text());signed['signature']='0'*128
        sidecar.write_text(json.dumps(signed));os.chmod(sidecar,0o600)
        result=evidence.inspect_coverage(self.ref,str(self.dest),key_directory=str(self.keys),require_authenticated=True)
        self.assertEqual(result['status'],'GAPS_DETECTED');self.assertEqual(result['invalid_authentication'],1)
        self.restore()
        for required in (False,True):
            with self.assertRaises(restore_lab.RecoveryBlocked):
                evidence.reconstruct_fenced(self.db,self.ref,self.dest/self.filename(op),self.backup,
                                            key_directory=str(self.keys),require_authenticated=required)

    def test_rotation_after_worker_sigkill_before_reference_ack(self):
        first=self.enable();op=self.add(1)
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=killed_before_signed_reference,args=(self.db,queue));worker.start()
        try:
            self.assertEqual(queue.get(timeout=15),'signature-published')
            worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
            second=auth.rotate(self.ref,str(self.keys));self.assertNotEqual(first['key_id'],second['key_id'])
            result=evidence.run_once(self.db,'recovery',now=111)
            self.assertEqual(result['status'],'DONE')
            coverage=evidence.inspect_coverage(self.ref,str(self.dest),key_directory=str(self.keys),require_authenticated=True)
            self.assertEqual((coverage['status'],coverage['authenticated_exports']),('OBSERVED_EXPORTS_VERIFIED',1))
            with closing(connect(self.db,mode='ro')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1 WHERE operation_id=?',(op,)).fetchone()[0],1)
        finally:
            if worker.is_alive():worker.kill();worker.join(5)
            queue.close()

    def test_signature_replay_and_untrusted_key_directory_fail_closed(self):
        self.enable()
        first=self.add(1);self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        second=self.add(2);self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        first_id=Path(self.filename(first)).stem;second_id=Path(self.filename(second)).stem
        first_signature=next(self.dest.glob(first_id+'.*.signature.json'))
        second_signature=next(self.dest.glob(second_id+'.*.signature.json'))
        second_signature.write_bytes(first_signature.read_bytes());os.chmod(second_signature,0o600)
        result=evidence.inspect_coverage(self.ref,str(self.dest),key_directory=str(self.keys),require_authenticated=True)
        self.assertEqual((result['status'],result['invalid_authentication']),('GAPS_DETECTED',1))
        private=next(self.keys.glob('*.private'));os.chmod(private,0o644)
        fd=os.open(self.keys,os.O_RDONLY|os.O_DIRECTORY)
        try:
            with self.assertRaises(auth.AuthenticationError):auth._read_key(fd,private.name)
        finally:os.close(fd)

    def test_existing_unsigned_is_labeled_and_auth_required_rejects(self):
        op=self.add(1);self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        enabled=self.enable();self.assertEqual(enabled['legacy_unsigned'],1)
        coverage=evidence.inspect_coverage(self.ref,str(self.dest),key_directory=str(self.keys))
        self.assertEqual(coverage['authenticity'],'UNSIGNED_LEGACY');self.assertEqual(coverage['unsigned_legacy_exports'],1)
        strict=evidence.inspect_coverage(self.ref,str(self.dest),key_directory=str(self.keys),require_authenticated=True)
        self.assertEqual(strict['status'],'GAPS_DETECTED')
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            evidence.reconstruct_fenced(self.db,self.ref,self.dest/self.filename(op),self.backup,
                                        key_directory=str(self.keys),require_authenticated=True)
        value=evidence.reconstruct_fenced(self.db,self.ref,self.dest/self.filename(op),self.backup,
                                          key_directory=str(self.keys),allow_unsigned_legacy=True)
        self.assertEqual(value['authenticity'],'UNSIGNED_LEGACY')


def killed_order_before_reference_ack(path,queue):
    from unittest.mock import patch
    from backend import order_evidence_export
    original=restore_lab._write
    def pause(ref,record):
        policy=record.get('cart_evidence_auth_v1') or {}
        if policy.get('order_signatures'):
            queue.put('order-signature-published')
            time.sleep(30)
        return original(ref,record)
    claim=order_lifecycle_outbox.claim(path,'old-order-worker',now=100,lease_seconds=10)
    order_lifecycle_outbox.deliver_local(path,claim['event_id'],'old-order-worker',claim['fence'],now=101)
    with patch.object(restore_lab,'_write',pause):
        order_evidence_export.export_claimed(path,claim['event_id'],'old-order-worker',claim['fence'],now=102)


class AuthenticatedOrderReferenceTest(unittest.TestCase):
    setUp=fixtures.CartEvidenceRecoveryTest.setUp
    tearDown=fixtures.CartEvidenceRecoveryTest.tearDown

    def enable(self):
        self.keys=self.dest.parent/'trusted-keys';self.keys.mkdir(mode=0o700)
        result=auth.configure(self.ref,str(self.keys),'synthetic-producer',evidence_directory=str(self.dest))
        os.environ['TWIGGY_EVIDENCE_KEY_DIRECTORY']=str(self.keys)
        return result

    def test_order_publication_rejects_destination_replaced_by_key_directory(self):
        from backend import order_evidence_export
        self.enable();self.place()
        claim=order_lifecycle_outbox.claim(self.db,'worker',now=100)
        order_lifecycle_outbox.deliver_local(self.db,claim['event_id'],'worker',claim['fence'],now=101)
        info=self.keys.stat()
        with closing(connect(self.db)) as db,db:
            db.execute('UPDATE order_evidence_policy_v1 SET directory=?,directory_device=?,directory_inode=?',
                       (str(self.keys),info.st_dev,info.st_ino))
        before=sorted(p.name for p in self.keys.iterdir())
        with self.assertRaises(auth.AuthenticationError):
            order_evidence_export.export_claimed(self.db,claim['event_id'],'worker',claim['fence'],now=102)
        self.assertEqual(sorted(p.name for p in self.keys.iterdir()),before)

    def place(self):
        from backend import commerce
        return commerce.place(self.db,1,self.catalog,self.confirmation,now=1000)['order_id']

    def test_committed_placement_and_cancellation_references_are_signed(self):
        from backend import commerce,order_evidence_export
        first=self.enable();order=self.place()
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        rotated=auth.rotate(self.ref,str(self.keys));self.assertNotEqual(first['key_id'],rotated['key_id'])
        self.assertEqual(commerce.track(self.db,1,order,now=1001,cancel=True)['state'],'CANCELLED')
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        (self.keys/(first['key_id']+'.private')).unlink()
        with closing(connect(self.db,mode='ro')) as db:
            policy=order_evidence_export._policy(db)
            events=db.execute('SELECT event_id FROM order_lifecycle_outbox_v1 ORDER BY sequence').fetchall()
            self.assertEqual(len(events),2)
            with restore_lab._lock(self.ref,False) as ref:
                record=restore_lab._read(ref)
                for (event,) in events:
                    payload,digest=order_evidence_export._expected(db,event,policy)
                    self.assertEqual(auth.verify_order_locked(record,policy,event,digest,json.loads(payload),str(self.keys),required=True),'ED25519_VERIFIED')
        for path in self.dest.glob('*.order-signature.json'):
            raw=path.read_text();self.assertNotIn('synthetic-private-allergen',raw);self.assertNotIn('profile_allergens',raw)

    def test_tampered_order_signature_blocks_outbox_ack(self):
        from backend import order_evidence_export
        self.enable();self.place()
        claim=order_lifecycle_outbox.claim(self.db,'worker',now=100)
        order_lifecycle_outbox.deliver_local(self.db,claim['event_id'],'worker',claim['fence'],now=101)
        order_evidence_export.export_claimed(self.db,claim['event_id'],'worker',claim['fence'],now=102)
        sidecar=next(self.dest.glob('*.order-signature.json'))
        data=json.loads(sidecar.read_text());data['signature']='0'*128
        sidecar.write_text(json.dumps(data));os.chmod(sidecar,0o600)
        with self.assertRaises(auth.AuthenticationError):
            order_lifecycle_outbox.acknowledge(self.db,claim['event_id'],'worker',claim['fence'],now=103)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT state FROM order_lifecycle_outbox_v1').fetchone()[0],'CLAIMED')

    def test_order_event_can_be_verified_after_disposable_primary_loss(self):
        self.enable();self.place()
        self.assertEqual(order_lifecycle_outbox.run_once(self.db,'worker')['status'],'DONE')
        with closing(connect(self.db,mode='ro')) as db:
            event=db.execute('SELECT event_id FROM order_lifecycle_outbox_v1').fetchone()[0]
        self.db.unlink()
        result=auth.inspect_order_reference(self.ref,str(self.dest),event,str(self.keys))
        self.assertEqual((result['status'],result['event_kind'],result['authorization']),
                         ('ED25519_VERIFIED','PLACED','NOT_GRANTED'))
        self.assertEqual((result['completeness'],result['external_merchant_effect']),('UNKNOWN','UNKNOWN'))
        output=subprocess.check_output([sys.executable,'-m','backend.evidence_auth_v14','verify-order',
            '--reference',str(self.ref),'--key-directory',str(self.keys),
            '--evidence-directory',str(self.dest),'--event-id',event],text=True)
        self.assertEqual(json.loads(output)['status'],'ED25519_VERIFIED')

    def test_sigkill_after_order_signature_before_anchor_then_rotation(self):
        from backend import order_evidence_export
        old=self.enable();order=self.place()
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue()
        worker=ctx.Process(target=killed_order_before_reference_ack,args=(self.db,queue));worker.start()
        try:
            self.assertEqual(queue.get(timeout=15),'order-signature-published')
            worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
            new=auth.rotate(self.ref,str(self.keys));self.assertNotEqual(old['key_id'],new['key_id'])
            claim=order_lifecycle_outbox.claim(self.db,'new-order-worker',now=111)
            self.assertGreater(claim['fence'],1)
            order_lifecycle_outbox.deliver_local(self.db,claim['event_id'],'new-order-worker',claim['fence'],now=112)
            order_evidence_export.export_claimed(self.db,claim['event_id'],'new-order-worker',claim['fence'],now=113)
            self.assertEqual(order_lifecycle_outbox.acknowledge(self.db,claim['event_id'],'new-order-worker',claim['fence'],now=114)['status'],'DONE')
            with closing(connect(self.db)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id=?',(order,)).fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM order_lifecycle_events_v1').fetchone()[0],1)
        finally:
            if worker.is_alive():worker.kill();worker.join(5)
            queue.close()
