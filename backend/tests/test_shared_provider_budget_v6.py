"""Atomic shared provider admission across distinct local workflows."""
import multiprocessing
import os
import signal
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from backend import durable_provider_attempts as journal


def reserve_race(path,workflow,barrier,queue):
    barrier.wait(timeout=10)
    try:queue.put(('ADMITTED',journal.reserve(path,workflow,1,'session',None,'groq','synthetic-model',30,20)))
    except journal.AdmissionError:queue.put(('REJECTED',None))


def reserve_then_wait(path,workflow,queue):
    queue.put(journal.reserve(path,workflow,1,'session',None,'groq','synthetic-model',30,20))
    time.sleep(30)


class SharedProviderBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=str(Path(self.tmp.name)/'synthetic.sqlite')
        migration=Path(__file__).resolve().parents[1]/'migrations'/'025_provider_shared_budgets.sql'
        with sqlite3.connect(self.db) as db:db.executescript(migration.read_text())
        self.env=patch.dict(os.environ,{'TWIGGY_GROQ_SHARED_TOKEN_LIMIT':'80'},clear=False);self.env.start()
        for wid in ('workflow_one','workflow_two'):journal.create(self.db,wid,1,'session',None,time.time()+120,3,None)
    def tearDown(self):self.env.stop();self.tmp.cleanup()
    def test_competing_processes_and_reported_usage(self):
        ctx=multiprocessing.get_context('spawn');barrier=ctx.Barrier(2);queue=ctx.Queue()
        processes=[ctx.Process(target=reserve_race,args=(self.db,wid,barrier,queue)) for wid in ('workflow_one','workflow_two')]
        for process in processes:process.start()
        try:
            for process in processes:process.join(15)
            self.assertTrue(all(process.exitcode==0 for process in processes))
            outcomes=[queue.get(timeout=3),queue.get(timeout=3)]
            self.assertEqual(sorted(item[0] for item in outcomes),['ADMITTED','REJECTED'])
            with sqlite3.connect(self.db) as db:
                attempt,wid=db.execute('SELECT attempt_id,workflow_id FROM provider_attempts_v1').fetchone()
            journal.transition(self.db,wid,1,'session',None,attempt,'DISPATCH_POSSIBLE','RESPONSE_RECEIVED')
            journal.transition(self.db,wid,1,'session',None,attempt,'RESPONSE_RECEIVED','REPORTED',(10,10))
            other='workflow_two' if wid=='workflow_one' else 'workflow_one'
            journal.reserve(self.db,other,1,'session',None,'groq','synthetic-model',30,20)
            with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1').fetchone()[0],2)
        finally:
            for process in processes:
                if process.is_alive():process.terminate();process.join(5)
            queue.close()
    def test_sigkill_keeps_reservation_and_unknown_blocks_even_after_env_removed(self):
        ctx=multiprocessing.get_context('spawn');queue=ctx.Queue();worker=ctx.Process(target=reserve_then_wait,args=(self.db,'workflow_one',queue));worker.start()
        try:
            attempt=queue.get(timeout=10);worker.kill();worker.join(5);self.assertEqual(worker.exitcode,-signal.SIGKILL)
            with patch.dict(os.environ,{},clear=True):
                with self.assertRaises(journal.AdmissionError):journal.reserve(self.db,'workflow_two',1,'session',None,'groq','synthetic-model',31,1)
                journal.transition(self.db,'workflow_one',1,'session',None,attempt,'DISPATCH_POSSIBLE','USAGE_UNKNOWN')
                with self.assertRaises(journal.AdmissionError):journal.reserve(self.db,'workflow_two',1,'session',None,'groq','synthetic-model',1,1)
                journal.reserve(self.db,'workflow_two',1,'session',None,'openai','synthetic-model',1,1)
            with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT token_limit FROM provider_shared_budgets_v1 WHERE provider=?',('groq',)).fetchone()[0],80)
        finally:
            if worker.is_alive():worker.terminate();worker.join(5)
            queue.close()
    def test_configuration_mismatch_fails_closed(self):
        with patch.dict(os.environ,{'TWIGGY_GROQ_SHARED_TOKEN_LIMIT':'81'}):
            with self.assertRaises(journal.AdmissionError):journal.reserve(self.db,'workflow_one',1,'session',None,'groq','synthetic-model',1,1)
        with patch.dict(os.environ,{'TWIGGY_GROQ_SHARED_TOKEN_LIMIT':'bad'}):
            with self.assertRaises(journal.AdmissionError):journal.reserve(self.db,'workflow_one',1,'session',None,'groq','synthetic-model',1,1)

class SharedAdmissionIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_provider_runtime_rejects_before_second_dispatch(self):
        from backend import provider_orchestration as orchestration, workflow_context
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'synthetic.sqlite')
            with sqlite3.connect(path) as db:
                for name in ('015_workflow_leases.sql','025_provider_shared_budgets.sql'):
                    db.executescript((Path(__file__).resolve().parents[1]/'migrations'/name).read_text())
            calls=[]
            async def provider():calls.append('called');return {'synthetic':True}
            adapter=orchestration.Adapter('groq','synthetic-model',frozenset({'structured_tools'}),provider)
            with patch.dict(os.environ,{'TWIGGY_GROQ_SHARED_TOKEN_LIMIT':'70'},clear=False):
                first=workflow_context.Workflow.start(1,reserved_output_tokens=30);first.journal_path=path;first.journal_session='first-session'
                first.admit_provider_request({'message':'synthetic'},1024)
                marker=workflow_context.CURRENT.set(first)
                try:await orchestration.choose([adapter],frozenset({'structured_tools'}),orchestration.ExecutionState.PRE_MUTATION,first.provider_budget)
                finally:workflow_context.CURRENT.reset(marker)
                second=workflow_context.Workflow.start(2,reserved_output_tokens=30);second.journal_path=path;second.journal_session='second-session'
                second.admit_provider_request({'message':'synthetic'},1024)
                marker=workflow_context.CURRENT.set(second)
                try:
                    with self.assertRaises(orchestration.Exhausted):await orchestration.choose([adapter],frozenset({'structured_tools'}),orchestration.ExecutionState.PRE_MUTATION,second.provider_budget)
                finally:workflow_context.CURRENT.reset(marker)
                self.assertEqual(calls,['called'])
                with sqlite3.connect(path) as db:self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1').fetchone()[0],1)
