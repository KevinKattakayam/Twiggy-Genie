"""Synthetic competing-process manual cart authority and owner recovery."""
import multiprocessing
import sqlite3
import unittest
from hashlib import sha256
from backend import cart_edit_journal as edits
from backend.dev_api import connect
from backend.tests import test_cart_edit_journal as fixtures

WORKFLOW='synthetic_manual_workflow_v14'
TOKEN='synthetic-manual-authority-v14'
NEW_TOKEN='synthetic-renewed-authority-v14'


def mutate(path,operation,ready,proceed,results,after_commit):
    digest=sha256(TOKEN.encode()).hexdigest()
    try:
        edits.prepare(path,1,operation,WORKFLOW,'d4',2,'set',1,bearer_digest=digest)
        edits.dispatch(path,1,operation,bearer_digest=digest)
        if after_commit:
            edits.apply(path,1,operation,WORKFLOW,'d4',2,'set',1,bearer_digest=digest)
            ready.set();proceed.wait(15);results.put('COMMITTED')
        else:
            ready.set();proceed.wait(15)
            edits.apply(path,1,operation,WORKFLOW,'d4',2,'set',1,bearer_digest=digest)
            results.put('COMMITTED')
    except edits.Conflict:results.put('REJECTED')


class ManualAuthorityTest(unittest.TestCase):
    def setUp(self):
        fixtures.CartEditJournalTest.setUp(self)
        with connect(self.path) as db:
            db.execute('INSERT INTO tokens VALUES(?,?)',(sha256(TOKEN.encode()).hexdigest(),1))
    def tearDown(self):fixtures.CartEditJournalTest.tearDown(self)

    def test_revocation_before_and_after_transaction_boundary(self):
        ctx=multiprocessing.get_context('spawn')
        for after_commit in (False,True):
            with self.subTest(after_commit=after_commit):
                op='synthetic_manual_operation_'+('after' if after_commit else 'before')
                ready=ctx.Event();proceed=ctx.Event();results=ctx.Queue()
                process=ctx.Process(target=mutate,args=(self.path,op,ready,proceed,results,after_commit));process.start()
                try:
                    self.assertTrue(ready.wait(15))
                    with connect(self.path) as db:
                        db.execute('DELETE FROM tokens WHERE token_hash=?',(sha256(TOKEN.encode()).hexdigest(),))
                    proceed.set();self.assertEqual(results.get(timeout=15),'COMMITTED' if after_commit else 'REJECTED')
                    process.join(10);self.assertEqual(process.exitcode,0)
                    with self.assertRaises(edits.Conflict):edits.reconcile(self.path,1,op,bearer_digest=sha256(TOKEN.encode()).hexdigest())
                    with connect(self.path) as db:
                        db.execute('INSERT OR IGNORE INTO tokens VALUES(?,?)',(sha256(NEW_TOKEN.encode()).hexdigest(),1))
                    result=edits.reconcile(self.path,1,op,bearer_digest=sha256(NEW_TOKEN.encode()).hexdigest())
                    self.assertEqual(result['status'],'COMMITTED' if after_commit else 'NOT_COMMITTED')
                    with sqlite3.connect(self.path) as db:
                        self.assertEqual(db.execute('SELECT quantity FROM cart_items WHERE user_id=1').fetchone()[0],2 if after_commit else 1)
                    if not after_commit:
                        with connect(self.path) as db:db.execute('INSERT INTO tokens VALUES(?,?)',(sha256(TOKEN.encode()).hexdigest(),1))
                finally:
                    proceed.set()
                    if process.is_alive():process.kill();process.join(5)
                    results.close()
