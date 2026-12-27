"""Cancellation admission and stale authority against a private SQLite fixture."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from contextlib import closing

from backend import accounts, commerce, durable_provider_attempts, provider_orchestration, workflow_context
from backend.dev_api import initialize, connect
from backend.tests.test_commerce import FIXTURE


class ChatCancellationTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=str(Path(self.tmp.name)/'db.sqlite')
        initialize(self.path)
        with closing(connect(self.path)) as db,db:
            db.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,?,?,?,?)',('veg','[]','Pune',500))
        commerce.setup(self.path,FIXTURE);accounts.migration(self.path)
        self.ctx=workflow_context.Workflow.start(1)
        self.ctx.journal_path=self.path;self.ctx.journal_session='session-one'
    def tearDown(self): self.tmp.cleanup()
    def test_cancel_before_provider_and_tool_admission(self):
        self.assertTrue(self.ctx.ensure_journal())
        with self.assertRaises(durable_provider_attempts.AdmissionError):
            durable_provider_attempts.cancel(self.path,self.ctx.workflow_id,2)
        self.assertEqual(durable_provider_attempts.cancel(self.path,self.ctx.workflow_id,1),'CANCELLATION_REQUESTED')
        with self.assertRaises(provider_orchestration.Exhausted):self.ctx.begin_attempt('groq','model')
        with self.assertRaises(provider_orchestration.Exhausted):self.ctx.admit_tool('add_to_cart')
        with closing(connect(self.path,mode='ro')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM provider_tool_admissions_v1').fetchone()[0],0)
    def test_in_flight_tool_does_not_become_cancelled_success(self):
        self.ctx.ensure_journal();self.ctx.admit_tool('add_to_cart')
        durable_provider_attempts.cancel(self.path,self.ctx.workflow_id,1)
        self.ctx.finish_journal()
        workflow=durable_provider_attempts.list_owner(self.path,1)[0]
        self.assertEqual(workflow['state'],'INTERRUPTED')
        self.assertEqual(workflow['cancellation_status'],'RECONCILIATION_REQUIRED')
    def test_revoked_bearer_cannot_cancel(self):
        self.ctx.ensure_journal();digest=sha256(b'test-token').hexdigest()
        with closing(connect(self.path)) as db,db: db.execute('INSERT INTO tokens(user_id,token_hash) VALUES(?,?)',(1,digest))
        with closing(connect(self.path)) as db,db: db.execute('DELETE FROM tokens WHERE token_hash=?',(digest,))
        with self.assertRaises(durable_provider_attempts.AdmissionError):
            durable_provider_attempts.cancel(self.path,self.ctx.workflow_id,1,bearer_digest=digest)
        self.assertFalse(durable_provider_attempts.list_owner(self.path,1)[0]['cancellation_requested'])

if __name__=='__main__': unittest.main()
