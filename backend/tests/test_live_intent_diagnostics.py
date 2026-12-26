"""Synthetic private diagnostics tests; no live requests or sockets."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import httpx
from backend import diagnostics
from tools.live_intent_diagnostic_server import bind_one_synthetic_session
from tools.live_flagship_acceptance import missing_review_reason

class LiveIntentDiagnosticTest(unittest.IsolatedAsyncioTestCase):
    async def test_single_authorized_session_and_context_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);database=root/'synthetic.sqlite3'
            with sqlite3.connect(database) as db:
                db.execute('create table users(id integer primary key)');db.execute('insert into users values(1)')
            journal=diagnostics.PrivateJournal(root/'evidence.jsonl')
            async def app(scope,receive,send):
                diagnostics.emit({'event':'test_synthetic'})
                await send({'type':'http.response.start','status':200,'headers':[]})
                await send({'type':'http.response.body','body':b'ok'})
            wrapped=bind_one_synthetic_session(app,database,journal,'a'*32,{'private-cookie':{'uid':1},'other-cookie':{'uid':2}})
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped),base_url='http://test') as c:
                    await c.post('/api/genie/chat')
                    await c.post('/api/genie/chat',headers={'Cookie':'twiggy_session=other-cookie'})
                    await c.post('/api/genie/chat',headers={'Cookie':'twiggy_session=private-cookie'})
                    await c.post('/api/genie/chat',headers={'Cookie':'twiggy_session=private-cookie'})
                self.assertIsNone(diagnostics.COLLECTOR.get())
            finally: journal.close()
            text=(root/'evidence.jsonl').read_text();rows=[json.loads(line) for line in text.splitlines()]
            self.assertEqual(rows,[{'correlation_id':'a'*32,'evaluation_stage':'intent','event':'test_synthetic'}])
            self.assertNotIn('cookie',text)

    async def test_context_is_reset_when_handler_raises(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);database=root/'synthetic.sqlite3'
            with sqlite3.connect(database) as db:
                db.execute('create table users(id integer primary key)');db.execute('insert into users values(1)')
            journal=diagnostics.PrivateJournal(root/'evidence.jsonl')
            async def app(scope,receive,send):
                diagnostics.emit({'event':'test_synthetic'})
                raise RuntimeError('synthetic failure')
            wrapped=bind_one_synthetic_session(app,database,journal,'b'*32,{'private-cookie':{'uid':1}})
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped),base_url='http://test') as c:
                    with self.assertRaises(RuntimeError):
                        await c.post('/api/genie/chat',headers={'Cookie':'twiggy_session=private-cookie'})
                self.assertIsNone(diagnostics.COLLECTOR.get())
            finally: journal.close()

    async def test_stage_sequence_is_bound_to_one_synthetic_session(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);database=root/'synthetic.sqlite3'
            with sqlite3.connect(database) as db:
                db.execute('create table users(id integer primary key)');db.execute('insert into users values(1)')
            journal=diagnostics.PrivateJournal(root/'evidence.jsonl')
            async def app(scope,receive,send):
                diagnostics.emit({'event':'synthetic_stage','stage':'validation'})
                await send({'type':'http.response.start','status':200,'headers':[]})
                await send({'type':'http.response.body','body':b'ok'})
            wrapped=bind_one_synthetic_session(app,database,journal,'c'*32,{'one':{'uid':1},'other':{'uid':1}},('intent','allocation','repair'))
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped),base_url='http://test') as c:
                    for cookie in ('one','other','one','one','one'):
                        await c.post('/api/genie/chat',headers={'Cookie':'twiggy_session='+cookie})
                self.assertIsNone(diagnostics.COLLECTOR.get())
            finally: journal.close()
            text=(root/'evidence.jsonl').read_text();rows=[json.loads(line) for line in text.splitlines()]
            self.assertEqual([r['evaluation_stage'] for r in rows],['intent','allocation','repair'])
            self.assertTrue(all(r['stage']=='validation' for r in rows))
            self.assertNotIn('other',text)

    def test_missing_review_is_never_a_success(self):
        self.assertEqual(missing_review_reason({},[]),('indeterminate','expected_review_not_returned'))
        self.assertEqual(missing_review_reason({},[{'event':'provider_completion','assistant_text':'which meal ?'}]),('indeterminate','clarification_requires_review'))
        self.assertEqual(missing_review_reason({'meal_operation_review':[{}]},[]),('interpretation_failure','single_edit_review_instead_of_batch'))
        self.assertEqual(missing_review_reason({},[{'event':'meal_review_validation','status':'rejected','reason':'policy'}]),('backend_policy_rejection','policy'))
        self.assertEqual(missing_review_reason({},[{'event':'meal_review_validation','status':'rejected','reason':'invalid_arguments_or_reference'}]),('interpretation_failure','invalid_arguments_or_reference'))
        self.assertEqual(missing_review_reason({},[{'event':'meal_planner_result','status':'UNKNOWN'}],'allocation'),('indeterminate','planner_result_unknown'))
        self.assertEqual(missing_review_reason({},[{'event':'meal_planner_result','status':'INFEASIBLE'}],'allocation'),('planner_failure','no_feasible_basket_established'))
