"""Independent source streams preserve selected operation order after restore."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from backend import (cancellation_reconstruction_evidence as cancellation, commerce,
    durable_provider_attempts, group_checkout_reconstruction as group_evidence,
    group_fractional_checkout as group_checkout, order_cancel_journal,
    ordered_reconstruction as ordered, placement_reconstruction_evidence as placement,
    restore_lab, workflow_lease)
from backend.dev_api import connect
from backend.tests import test_group_checkout_reconstruction_v27 as fixture
from backend.tests import test_group_checkout_v7 as group_fixture
from backend.tests.test_commerce import FIXTURE

TOKEN='synthetic-ordered-cancel-bearer';SESSION='synthetic-ordered-cancel-session'
WORKFLOW='synthetic-ordered-cancel-workflow';WORKER='synthetic-ordered-cancel-worker'
OPERATION='synthetic-ordered-cancel-operation'


class OrderedCancellationTest(unittest.TestCase):
    def setUp(self):
        original=restore_lab.backup
        def with_prior_order(database,reference,destination):
            self.backed_order=commerce.place(self.db,4,FIXTURE,self.individual_confirmation)['order_id']
            commerce.update_cart(self.db,4,FIXTURE,'d4',1,'add',None,None,None,None,False)
            self.individual_confirmation=commerce.preview(self.db,4,FIXTURE)['confirmation_id']
            with closing(connect(self.db)) as db,db:
                db.execute('INSERT INTO tokens(token_hash,user_id) VALUES(?,4)',(sha256(TOKEN.encode()).hexdigest(),))
            return original(database,reference,destination)
        with patch.object(restore_lab,'backup',side_effect=with_prior_order):
            fixture.GroupReconstructionTests.setUp(self)
        placement.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        cancellation.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        ordered.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        with closing(connect(self.db)) as db:binding=db.recovery_binding
        durable_provider_attempts.create(self.db,WORKFLOW,4,SESSION,binding,time.time()+120,1,None)
        fence=workflow_lease.acquire(self.db,WORKFLOW,4,SESSION,binding,WORKER,seconds=120)
        self.lease=(sha256(WORKER.encode()).hexdigest(),fence)

    def tearDown(self):fixture.GroupReconstructionTests.tearDown(self)
    restore=fixture.GroupReconstructionTests.restore

    def test_placement_cancellation_group_order_are_reconstructed_in_order(self):
        placed=commerce.place(self.db,4,FIXTURE,self.individual_confirmation)
        placement.export(self.db,4,sha256(self.individual_confirmation.encode()).hexdigest(),str(self.ref),str(self.keys))
        order_cancel_journal.prepare(self.db,4,OPERATION,WORKFLOW,self.backed_order,SESSION,TOKEN,self.lease)
        order_cancel_journal.dispatch(self.db,4,OPERATION)
        order_cancel_journal.apply(self.db,4,OPERATION,WORKFLOW,self.backed_order)
        cancellation.export(self.db,4,OPERATION,str(self.ref),str(self.keys))
        group=group_checkout.approve(self.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,self.gid,self.draft['checkout_id'],'order')
        group_evidence.export(self.db,1,self.gid,self.draft['checkout_id'],str(self.ref),str(self.keys))
        paths=[]
        for sequence in (1,2,3):
            item=ordered.export(self.db,sequence,str(self.ref),str(self.keys))
            self.assertEqual(item['status'],'EXPORTED');paths.append(self.dest/(item['evidence_id']+'.json'))
        self.assertEqual([json.loads(path.read_text())['body']['kind'] for path in paths],['placement','cancellation','group_checkout'])
        self.restore()
        with patch.object(order_cancel_journal,'apply',side_effect=AssertionError('customer cancellation must not replay')):
            with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),paths[1],str(self.backup),str(self.keys))
            for path in paths:
                result=ordered.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
                self.assertEqual((result['status'],result['admission'],result['tail']),('RECONSTRUCTED','BLOCKED','UNKNOWN'))
            self.assertEqual(ordered.reconstruct_fenced(self.db,str(self.ref),paths[2],str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNotNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.backed_order,)).fetchone()[0])
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id IN (?,?)',(placed['order_id'],group['order_id'])).fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_applied_v1').fetchone()[0],3)

    def test_unenrolled_cancellation_does_not_claim_ordering_coverage(self):
        with closing(connect(self.db)) as db,db:
            db.execute("DELETE FROM ordered_reconstruction_streams_v1 WHERE source_type='cancellation'")
        order_cancel_journal.prepare(self.db,4,OPERATION,WORKFLOW,self.backed_order,SESSION,TOKEN,self.lease)
        order_cancel_journal.dispatch(self.db,4,OPERATION)
        order_cancel_journal.apply(self.db,4,OPERATION,WORKFLOW,self.backed_order)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM cancel_reconstruction_evidence_v1').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_journal_v1').fetchone()[0],1)
        cancellation.export(self.db,4,OPERATION,str(self.ref),str(self.keys))
        gap=ordered.export(self.db,1,str(self.ref),str(self.keys))
        self.assertEqual(gap['status'],'GAP_RECORDED')
        path=self.dest/(gap['evidence_id']+'.json');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            ordered.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))

    def test_upgraded_policy_does_not_retroactively_enroll_cancellation(self):
        from backend import accounts
        with closing(connect(self.db)) as db,db:
            db.execute('DROP TABLE ordered_reconstruction_streams_v1')
            db.execute("DELETE FROM schema_migrations WHERE name='055_ordered_stream_enrollment.sql'")
        accounts.migration(self.db)
        with closing(connect(self.db)) as db:
            self.assertEqual({row[0] for row in db.execute('SELECT source_type FROM ordered_reconstruction_streams_v1')},
                             {'placement','group_checkout'})
        order_cancel_journal.prepare(self.db,4,OPERATION,WORKFLOW,self.backed_order,SESSION,TOKEN,self.lease)
        order_cancel_journal.dispatch(self.db,4,OPERATION)
        order_cancel_journal.apply(self.db,4,OPERATION,WORKFLOW,self.backed_order)
        cancellation.export(self.db,4,OPERATION,str(self.ref),str(self.keys))
        self.assertEqual(ordered.export(self.db,1,str(self.ref),str(self.keys))['status'],'GAP_RECORDED')

    def test_source_tampering_rejects_reconstruction_without_effect(self):
        order_cancel_journal.prepare(self.db,4,OPERATION,WORKFLOW,self.backed_order,SESSION,TOKEN,self.lease)
        order_cancel_journal.dispatch(self.db,4,OPERATION)
        order_cancel_journal.apply(self.db,4,OPERATION,WORKFLOW,self.backed_order)
        source=cancellation.export(self.db,4,OPERATION,str(self.ref),str(self.keys))
        entry=ordered.export(self.db,1,str(self.ref),str(self.keys))
        source_path=self.dest/(source['evidence_id']+'.json')
        value=json.loads(source_path.read_text());value['body']['order_id']='forged-order';source_path.write_text(json.dumps(value))
        self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            ordered.reconstruct_fenced(self.db,str(self.ref),self.dest/(entry['evidence_id']+'.json'),str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.backed_order,)).fetchone()[0])

    def test_failed_ordered_capture_rolls_back_cancellation_and_both_evidence_rows(self):
        order_cancel_journal.prepare(self.db,4,OPERATION,WORKFLOW,self.backed_order,SESSION,TOKEN,self.lease)
        order_cancel_journal.dispatch(self.db,4,OPERATION)
        real=ordered.capture
        def fail(*args,**kwargs):
            real(*args,**kwargs);raise RuntimeError('synthetic capture interruption')
        with patch.object(ordered,'capture',side_effect=fail):
            with self.assertRaises(RuntimeError):order_cancel_journal.apply(self.db,4,OPERATION,WORKFLOW,self.backed_order)
        with closing(connect(self.db)) as db:
            self.assertIsNone(db.execute('SELECT cancelled_at FROM orders WHERE id=?',(self.backed_order,)).fetchone()[0])
            self.assertEqual(db.execute('SELECT count(*) FROM cancel_reconstruction_evidence_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_journal_v1').fetchone()[0],0)


if __name__=='__main__':unittest.main()
