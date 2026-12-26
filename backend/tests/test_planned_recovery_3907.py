import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from backend import commerce, cart_lifecycle, planned_recovery, restore_lab
from backend.dev_api import connect,initialize

FIXTURE=json.loads((Path(__file__).parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']


class PlannedRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=self.root/'db';self.ref=self.root/'ref'
        with patch.dict(os.environ,{},clear=False):
            os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None);initialize(self.db)
            with closing(connect(self.db)) as db,db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',500)")
            commerce.setup(self.db,FIXTURE)
        restore_lab.initialize(self.db,self.ref)
        self.env=patch.dict(os.environ,{'TWIGGY_RECOVERY_REFERENCE':str(self.ref),'TWIGGY_PLANNED_RECOVERY_PILOT':'synthetic-only'});self.env.start()
    def tearDown(self):self.env.stop();self.tmp.cleanup()

    def add(self,op='operation_plan_0001',workflow='workflow_plan_0001',version=0):
        prepared=cart_lifecycle.prepare(self.db,1,op,workflow,'d4',1,version)
        if prepared!='COMMITTED':cart_lifecycle.dispatch(self.db,1,op)
        return commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False,
            expected_cart_version=version,operation_id=op,workflow_id=workflow)

    def test_reviewed_cancel_restores_known_commit_without_replay(self):
        backup=planned_recovery.create_backup(self.db,self.ref);self.add()
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,'operation_plan_0001')['status'],'COMMITTED')
        preview=commerce.preview(self.db,1,FIXTURE)['confirmation_id']
        prepared=planned_recovery.prepare(self.db,self.ref,backup['name'])
        self.assertEqual(prepared['epoch'],1)
        planned_recovery.install(self.db,self.ref)
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
        review=planned_recovery.review(self.db,self.ref)
        self.assertEqual((review['can_apply'],review['plan']['post_backup_commits']),(True,1))
        with self.assertRaises(restore_lab.RecoveryBlocked):planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,'bad')
        result=planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,review['review_digest'])
        self.assertEqual(result['action'],'CANCEL_ROLLBACK_ADOPT_PRE_RESTORE')
        with self.assertRaises(commerce.Rejected):commerce.place(self.db,1,FIXTURE,preview)
        retry=self.add();self.assertTrue(retry['operation']['replayed'])
        self.add('operation_plan_0002','workflow_plan_0002',1)
        with closing(connect(self.db)) as db:
            self.assertEqual(commerce.rows(db,1),{'d4':2})
            self.assertEqual(db.execute('SELECT count(*) FROM cart_operations_v1').fetchone()[0],2)

    def test_unknown_operation_blocks_resolution(self):
        backup=planned_recovery.create_backup(self.db,self.ref)
        cart_lifecycle.prepare(self.db,1,'operation_plan_0001','workflow_plan_0001','d4',1,0)
        planned_recovery.prepare(self.db,self.ref,backup['name']);planned_recovery.install(self.db,self.ref)
        review=planned_recovery.review(self.db,self.ref)
        self.assertFalse(review['can_apply']);self.assertEqual(review['plan']['unknown']['cart_pending'],1)
        with self.assertRaises(restore_lab.RecoveryBlocked):planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,review['review_digest'])
        with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db)

    def test_interrupted_adoption_stays_fenced_and_can_repeat(self):
        backup=planned_recovery.create_backup(self.db,self.ref);self.add();planned_recovery.prepare(self.db,self.ref,backup['name']);planned_recovery.install(self.db,self.ref)
        review=planned_recovery.review(self.db,self.ref);real=restore_lab._write
        def failure(ref,record):
            if record['state']=='READY':raise OSError('injected crash')
            return real(ref,record)
        with patch.object(restore_lab,'_write',side_effect=failure):
            with self.assertRaises(OSError):planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,review['review_digest'])
        with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db)
        result=planned_recovery.cancel_rollback_and_adopt(self.db,self.ref,review['review_digest'])
        self.assertEqual(result['epoch'],1)
        with closing(connect(self.db)) as db:self.assertEqual(commerce.rows(db,1),{'d4':1})

    def test_tampered_pre_restore_evidence_never_unfences(self):
        backup=planned_recovery.create_backup(self.db,self.ref);prepared=planned_recovery.prepare(self.db,self.ref,backup['name']);planned_recovery.install(self.db,self.ref)
        evidence=self.root/'planned-evidence'/prepared['pre_restore_snapshot']['name']
        with open(evidence,'ab') as f:f.write(b'x')
        with self.assertRaises(restore_lab.RecoveryBlocked):planned_recovery.review(self.db,self.ref)
        with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db)
