import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from backend import commerce, proposals, recovery, restore_lab, cart_lifecycle, catalog_revision, decision_receipt
from backend.dev_api import connect, initialize

FIXTURE=json.loads((Path(__file__).parents[2]/'data/fixtures/restaurants.json').read_text())['restaurants']


def held_transaction(path,reference,entered,release):
    with patch.dict(os.environ,{'TWIGGY_RECOVERY_REFERENCE':str(reference)}):
        with closing(connect(path)) as db,db:
            db.execute('BEGIN IMMEDIATE');entered.set();release.wait(10)


def prepare_restore(path,reference,backup,done):
    restore_lab.prepare(path,reference,backup);done.set()


class RecoveryAdmissionTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.db=self.root/'db.sqlite';self.reference=self.root/'reference';self.backup=self.root/'backup.sqlite'
        with patch.dict(os.environ,{},clear=False):
            os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
            initialize(self.db)
            with closing(connect(self.db)) as db,db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',500)")
            commerce.setup(self.db,FIXTURE)
        self.initial=restore_lab.initialize(self.db,self.reference)
        self.env=patch.dict(os.environ,{'TWIGGY_RECOVERY_REFERENCE':str(self.reference)});self.env.start()

    def tearDown(self):self.env.stop();self.tmp.cleanup()

    def rotate_synthetic_epoch(self):
        # Controlled synthetic state transition, not a production restore procedure.
        with restore_lab._lock(self.reference,True) as ref:
            record=restore_lab._read(ref)
            with restore_lab._connect(self.db) as db:
                db.execute('UPDATE restore_lab_identity SET epoch=epoch+1')
            record['epoch']+=1;restore_lab._write(ref,record)

    def test_missing_reference_and_unconfigured_enrollment_fail_closed(self):
        with closing(connect(self.db)) as db:
            self.assertEqual(db.recovery_binding['epoch'],0)
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db)
        self.reference.unlink()
        with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db)
        with self.assertRaises(restore_lab.RecoveryBlocked):restore_lab.initialize(self.db,self.reference)

    def test_epoch_invalidates_pending_proposal_and_preview_but_not_committed_retry(self):
        commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False)
        proposal=proposals.create(self.db,1,'budgets',budget_change={'budget_paise':30000,'expected_cart_version':1})['proposals'][0]['proposal_id']
        preview=commerce.preview(self.db,1,FIXTURE)['confirmation_id']
        self.rotate_synthetic_epoch()
        with self.assertRaises(commerce.Rejected):proposals.apply(self.db,1,proposal)
        with self.assertRaises(commerce.Rejected):commerce.place(self.db,1,FIXTURE,preview)
        with closing(connect(self.db)) as db:self.assertEqual(commerce.rows(db,1),{'d4':1})
        fresh=commerce.preview(self.db,1,FIXTURE)['confirmation_id']
        result=commerce.place(self.db,1,FIXTURE,fresh)
        self.rotate_synthetic_epoch()
        retry=commerce.place(self.db,1,FIXTURE,fresh)
        self.assertEqual((retry['order_id'],retry['retry']),(result['order_id'],True))

    def test_provider_workflow_epoch_change_blocks_cart_preparation_and_tool_dispatch(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from backend import genie, workflow_context, provider_orchestration
        with closing(connect(self.db)) as db: binding=dict(db.recovery_binding)
        workflow=workflow_context.Workflow.start(1,recovery_binding=binding)
        self.rotate_synthetic_epoch()
        with self.assertRaises(cart_lifecycle.Conflict):
            cart_lifecycle.prepare(self.db,1,'operation_epoch_0003','workflow_epoch_00003',
                                   'd4',1,0,expected_recovery_binding=binding)
        async def run():
            session=SimpleNamespace(call_tool=AsyncMock())
            marker=workflow_context.CURRENT.set(workflow)
            try:
                with patch.object(genie,'DB',str(self.db)):
                    with self.assertRaises(provider_orchestration.Exhausted):
                        await genie.call(session,'add_to_cart',{'dish_id':'d4'})
                self.assertEqual(session.call_tool.await_count,0)
            finally:workflow_context.CURRENT.reset(marker)
        asyncio.run(run())
        with closing(connect(self.db)) as db:
            self.assertEqual(commerce.rows(db,1),{})
            self.assertEqual(db.execute('SELECT count(*) FROM cart_dispatch_v1').fetchone()[0],0)

    def test_pending_discovery_respects_epoch_and_restore_fence(self):
        op='operation_pending_epoch_01';workflow='workflow_pending_epoch_01'
        cart_lifecycle.prepare(self.db,1,op,workflow,'d4',1,0);cart_lifecycle.dispatch(self.db,1,op)
        self.assertEqual(cart_lifecycle.list_pending(self.db,1)['operations'][0]['operation_id'],op)
        self.rotate_synthetic_epoch()
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'UNKNOWN')
        self.assertEqual(cart_lifecycle.list_pending(self.db,1)['operations'][0]['operation_id'],op)
        restore_lab.backup(self.db,self.reference,self.backup)
        restore_lab.prepare(self.db,self.reference,self.backup)
        with self.assertRaises(restore_lab.RecoveryBlocked):cart_lifecycle.list_pending(self.db,1)
        with self.assertRaises(restore_lab.RecoveryBlocked):cart_lifecycle.reconcile(self.db,1,op)

    def test_prepared_and_dispatched_operations_reject_epoch_change(self):
        op='operation_epoch_0001'; workflow='workflow_epoch_00001'
        self.assertEqual(cart_lifecycle.prepare(self.db,1,op,workflow,'d4',1,0),'PREPARED')
        cart_lifecycle.dispatch(self.db,1,op)
        self.rotate_synthetic_epoch()
        with self.assertRaises(cart_lifecycle.Conflict):cart_lifecycle.dispatch(self.db,1,op)
        with self.assertRaises(commerce.Rejected):
            commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False,
                                 expected_cart_version=0,operation_id=op,workflow_id=workflow)
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'UNKNOWN')
        with closing(connect(self.db)) as db:
            self.assertEqual(commerce.rows(db,1),{})
            self.assertEqual(db.execute('SELECT state FROM cart_dispatch_v1 WHERE operation_id=?',(op,)).fetchone()[0],'DISPATCH_PENDING')

    def test_committed_cart_operation_retry_after_epoch_change(self):
        op='operation_epoch_0002'; workflow='workflow_epoch_00002'
        cart_lifecycle.prepare(self.db,1,op,workflow,'d4',1,0);cart_lifecycle.dispatch(self.db,1,op)
        original=commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False,
                                      expected_cart_version=0,operation_id=op,workflow_id=workflow)
        self.rotate_synthetic_epoch()
        self.assertEqual(cart_lifecycle.prepare(self.db,1,op,workflow,'d4',1,0),'COMMITTED')
        retried=commerce.update_cart(self.db,1,FIXTURE,'d4',1,'add',None,None,None,None,False,
                                     expected_cart_version=0,operation_id=op,workflow_id=workflow)
        self.assertTrue(retried['operation']['replayed'])
        self.assertEqual(retried['operation']['result_cart_version'],original['operation']['result_cart_version'])
        self.assertEqual(cart_lifecycle.reconcile(self.db,1,op)['status'],'COMMITTED')

    def test_caller_owned_catalog_and_receipt_connections_require_admission(self):
        import sqlite3
        with sqlite3.connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            with self.assertRaises(restore_lab.RecoveryBlocked):catalog_revision.replace_catalog(db,menu)
            with self.assertRaises(restore_lab.RecoveryBlocked):decision_receipt.store(db,1,{})
            db.rollback()
        with closing(connect(self.db)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            self.assertEqual(catalog_revision.replace_catalog(db,menu)['completeness'],'unchanged')

    def test_direct_recovery_save_uses_admission(self):
        self.reference.unlink()
        with self.assertRaises(restore_lab.RecoveryBlocked):
            recovery.save(self.db,'secret',1,'confirmation','bearer')

    def test_active_connection_blocks_restore_until_closed(self):
        restore_lab.backup(self.db,self.reference,self.backup)
        entered=multiprocessing.Event();release=multiprocessing.Event();done=multiprocessing.Event()
        owner=multiprocessing.Process(target=held_transaction,args=(self.db,self.reference,entered,release));owner.start();self.assertTrue(entered.wait(5))
        restorer=multiprocessing.Process(target=prepare_restore,args=(self.db,self.reference,self.backup,done));restorer.start()
        self.assertFalse(done.wait(.2));release.set();owner.join(10);restorer.join(10)
        self.assertEqual((owner.exitcode,restorer.exitcode),(0,0));self.assertTrue(done.is_set())
        with self.assertRaises(restore_lab.RecoveryBlocked):connect(self.db)
