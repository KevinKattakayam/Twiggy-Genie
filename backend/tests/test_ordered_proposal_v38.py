"""Ordered recovery of independently verified reviewed proposals."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from backend import commerce, group_fractional_checkout as checkout, ordered_reconstruction as ordered
from backend import group_checkout_reconstruction as group_evidence, placement_reconstruction_evidence as placement
from backend import proposal_reconstruction_evidence as evidence, proposals, restore_lab
from backend.dev_api import connect
from backend.tests import test_group_checkout_reconstruction_v27 as fixture
from backend.tests import test_group_checkout_v7 as group_fixture
from backend.tests.test_commerce import FIXTURE


class OrderedProposalTest(unittest.TestCase):
    def setUp(self):
        original=restore_lab.backup
        def with_proposal(database,reference,destination):
            with closing(connect(self.db)) as db,db:
                db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',
                    [(5,'veg','[]','Pune',1000),(6,'veg','[]','Pune',1000)])
            commerce.update_cart(self.db,5,FIXTURE,'d4',1,'add',None,None,None,None,False)
            commerce.update_cart(self.db,6,FIXTURE,'d1',1,'add',None,None,None,None,False)
            self.token=proposals.create(self.db,5,'cart_edit',target='d4',cart_edit={'operation':'set','quantity':2})['proposals'][0]['proposal_id']
            self.other_token=proposals.create(self.db,6,'cart_edit',target='d1',cart_edit={'operation':'set','quantity':3})['proposals'][0]['proposal_id']
            return original(database,reference,destination)
        with patch.object(restore_lab,'backup',side_effect=with_proposal):fixture.GroupReconstructionTests.setUp(self)
        placement.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        evidence.enable(self.db,str(self.backup),str(self.ref),str(self.keys))
        ordered.enable(self.db,str(self.backup),str(self.ref),str(self.keys))

    def tearDown(self):fixture.GroupReconstructionTests.tearDown(self)
    restore=fixture.GroupReconstructionTests.restore

    def _export_proposal(self,token,uid=5):
        ident=sha256(token.encode()).hexdigest()
        result=evidence.export(self.db,uid,ident,str(self.ref),str(self.keys))
        return result,self.dest/(result['evidence_id']+'.json')

    def test_review_then_group_checkout_reconstructs_in_order_without_replay(self):
        proposals.apply(self.db,5,self.token)
        first,_=self._export_proposal(self.token)
        self.assertEqual(first['status'],'EXPORTED')
        proposals.apply(self.db,6,self.other_token)
        self.assertEqual(self._export_proposal(self.other_token,6)[0]['status'],'EXPORTED')
        group=checkout.approve(self.db,1,group_fixture.TOKENS[1],group_fixture.SESSION,self.gid,self.draft['checkout_id'],'order')
        self.assertEqual(group_evidence.export(self.db,1,self.gid,self.draft['checkout_id'],str(self.ref),str(self.keys))['status'],'EXPORTED')
        entries=[ordered.export(self.db,n,str(self.ref),str(self.keys)) for n in (1,2,3)]
        paths=[self.dest/(entry['evidence_id']+'.json') for entry in entries]
        self.assertEqual([json.loads(path.read_text())['body']['kind'] for path in paths],['proposal','proposal','group_checkout'])
        self.restore()
        with patch.object(proposals,'apply',side_effect=AssertionError('do not replay approval')),patch.object(checkout,'approve',side_effect=AssertionError('do not replay checkout')):
            with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),paths[1],str(self.backup),str(self.keys))
            for path in paths:
                result=ordered.reconstruct_fenced(self.db,str(self.ref),path,str(self.backup),str(self.keys))
                self.assertEqual((result['status'],result['admission'],result['tail']),('RECONSTRUCTED','BLOCKED','UNKNOWN'))
            self.assertEqual(ordered.reconstruct_fenced(self.db,str(self.ref),paths[2],str(self.backup),str(self.keys))['status'],'ALREADY_RECONSTRUCTED')
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=5 AND dish_id=?',('d4',)).fetchone(),(2,))
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=6 AND dish_id=?',('d1',)).fetchone(),(3,))
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE id=?',(group['order_id'],)).fetchone(),(1,))

    def test_tampered_source_cannot_apply_a_proposal(self):
        proposals.apply(self.db,5,self.token);_,source=self._export_proposal(self.token)
        entry=ordered.export(self.db,1,str(self.ref),str(self.keys))
        forged=json.loads(source.read_text());forged['body']['after']['items'][0][1]=3
        source.write_text(json.dumps(forged));self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            ordered.reconstruct_fenced(self.db,str(self.ref),self.dest/(entry['evidence_id']+'.json'),str(self.backup),str(self.keys))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=5 AND dish_id=?',('d4',)).fetchone(),(1,))

    def test_late_enrollment_records_gap_and_cannot_reconstruct(self):
        # Recreate the state where ordered recovery predates this optional
        # source policy; enabling that policy later must not backdate coverage.
        with closing(connect(self.db)) as db,db:
            db.execute("DELETE FROM ordered_reconstruction_streams_v1 WHERE source_type='proposal'")
            db.execute('DELETE FROM proposal_reconstruction_policy_v1')
        self.assertEqual(evidence.enable(self.db,str(self.backup),str(self.ref),str(self.keys))['status'],'ENABLED')
        proposals.apply(self.db,5,self.token);self._export_proposal(self.token)
        entry=ordered.export(self.db,1,str(self.ref),str(self.keys))
        self.assertEqual(entry['status'],'GAP_RECORDED');self.restore()
        with self.assertRaises(restore_lab.RecoveryBlocked):ordered.reconstruct_fenced(self.db,str(self.ref),self.dest/(entry['evidence_id']+'.json'),str(self.backup),str(self.keys))

    def test_unavailable_backup_precondition_records_blocking_gap(self):
        proposals.apply(self.db,5,self.token);self._export_proposal(self.token)
        newer=proposals.create(self.db,5,'cart_edit',target='d4',cart_edit={'operation':'set','quantity':3})['proposals'][0]['proposal_id']
        proposals.apply(self.db,5,newer);second,_=self._export_proposal(newer)
        self.assertEqual(second['status'],'GAP_RECORDED')
        self.assertEqual(ordered.export(self.db,1,str(self.ref),str(self.keys))['status'],'EXPORTED')
        self.assertEqual(ordered.export(self.db,2,str(self.ref),str(self.keys))['status'],'GAP_RECORDED')

    def test_ordered_capture_failure_rolls_back_proposal_application(self):
        real=ordered.capture
        def fail(*args,**kwargs):
            real(*args,**kwargs);raise RuntimeError('synthetic capture interruption')
        with patch.object(ordered,'capture',side_effect=fail):
            with self.assertRaises(RuntimeError):proposals.apply(self.db,5,self.token)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=5 AND dish_id=?',('d4',)).fetchone(),(1,))
            self.assertEqual(db.execute('SELECT count(*) FROM proposal_reconstruction_evidence_v1').fetchone(),(0,))
            self.assertEqual(db.execute('SELECT count(*) FROM ordered_reconstruction_journal_v1').fetchone(),(0,))


if __name__=='__main__':unittest.main()
