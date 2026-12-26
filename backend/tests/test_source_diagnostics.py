import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from backend import diagnostics, genie, groq


class SourceDiagnosticsTest(unittest.IsolatedAsyncioTestCase):
    async def test_mock_provider_identifiers_and_absent_report(self):
        rows=[]
        marker=diagnostics.COLLECTOR.set(rows)
        try:
            def handler(request):
                return httpx.Response(200,json={'model':'reported/model-v2','choices':[{'message':{'role':'assistant','content':'ok'},'finish_reason':'stop'}]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await groq.complete(client,'gsk_private_test','configured/model-v1',[],[])
        finally:
            diagnostics.COLLECTOR.reset(marker)
        self.assertEqual(rows[0],{'event':'provider_response','provider':'groq','configured_model':'configured/model-v1','reported_model':'reported/model-v2'})
        self.assertEqual(rows[1]['event'],'provider_completion')
        self.assertEqual(rows[1]['finish_reason'],'stop')
        self.assertIsNone(rows[1]['input_tokens'])
        self.assertNotIn('gsk_private_test',json.dumps(rows))

    def test_allowlist_redacts_untrusted_arguments_and_invalid_input(self):
        secret='Bearer gsk_private_test 123 Hidden Road'
        result=diagnostics.arguments(json.dumps({'query':secret,'quantity':2,'operation':'add','authorization':secret,'address':secret}))
        self.assertEqual(result['fields']['quantity'],2)
        self.assertNotIn(secret,json.dumps(result))
        self.assertNotIn('authorization',json.dumps(result))
        self.assertEqual(diagnostics.arguments('{')['parse'],'invalid')
        self.assertIsNone(diagnostics.model_id('gsk_private_test'))

    async def test_synthetic_provider_tool_diagnostics_allowlist_sensitive_fields(self):
        secret='gsk_private_test 123 Hidden Road'
        calls=[{'id':'id','type':'function','function':{'name':'review_meal_batch','arguments':json.dumps({
            'operations':[{'operation':'add_slot','slot_id':secret,'quantity':2},
                          {'operation':'set_requirements','slot_id':secret,'requirements':{'diet':'jain','allergens':[secret]}}],
            'request_allergens':['peanut',secret],'password':secret})}}]
        rows=[];marker=diagnostics.COLLECTOR.set(rows)
        try:
            def handler(request):
                return httpx.Response(200,json={'model':'reported/model','usage':{'prompt_tokens':10,'completion_tokens':4},
                    'choices':[{'message':{'role':'assistant','content':secret,'tool_calls':calls},'finish_reason':'tool_calls'}]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await groq.complete(client,'synthetic-key','configured/model',[],[])
        finally: diagnostics.COLLECTOR.reset(marker)
        encoded=json.dumps(rows)
        for sensitive in ('gsk_private_test','Hidden','Road','password','slot_id','123'): self.assertNotIn(sensitive,encoded)
        proposal=next(row for row in rows if row['event']=='provider_tool_proposal')
        self.assertEqual(proposal['tool'],'review_meal_batch')
        self.assertEqual(proposal['arguments']['operations'][0]['quantity'],2)
        self.assertEqual(proposal['arguments']['request_allergens'],['peanut','other'])

    def test_disabled_by_default_and_failing_collector_cannot_raise(self):
        diagnostics.emit({'event':'nothing'})
        class Broken:
            def append(self, value): raise OSError('failed')
        marker=diagnostics.COLLECTOR.set(Broken())
        try: diagnostics.emit({'event':'anything'})
        finally: diagnostics.COLLECTOR.reset(marker)

    def test_review_serialization_failure_is_reported_without_payload(self):
        rows=[]; marker=diagnostics.COLLECTOR.set(rows)
        try:
            with self.assertRaises(TypeError): genie.event('meal_batch_review',{'private':object()})
        finally: diagnostics.COLLECTOR.reset(marker)
        self.assertEqual(rows,[{'event':'public_review_serialized','kind':'meal_batch_review','status':'failed'}])

    async def test_actual_mcp_boundary_records_invocation_and_result(self):
        records=[]; marker=diagnostics.COLLECTOR.set(records)
        try:
            with patch.object(genie, 'call', new=AsyncMock(return_value={'status':'OK','data':{}})):
                result=await genie.execute_tool(None,'view_cart',{})
        finally: diagnostics.COLLECTOR.reset(marker)
        self.assertEqual(result['status'],'OK')
        self.assertEqual([r['event'] for r in records],['mcp_invocation','mcp_result'])

    def test_private_journal_cannot_overwrite_or_follow_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); journal=diagnostics.PrivateJournal(root/'evidence.jsonl')
            journal.append({'event':'mock'}); journal.close()
            self.assertEqual((root/'evidence.jsonl').stat().st_mode & 0o777,0o600)
            with self.assertRaises(FileExistsError): diagnostics.PrivateJournal(root/'evidence.jsonl')
            os.symlink(root/'evidence.jsonl',root/'link')
            with self.assertRaises(FileExistsError): diagnostics.PrivateJournal(root/'link')
            (root/'public').mkdir(mode=0o755)
            # mkdir is filtered by the caller's umask; set and verify the
            # actual bits so this is genuinely an unsafe-directory test.
            (root/'public').chmod(0o755)
            self.assertEqual((root/'public').stat().st_mode & 0o777,0o755)
            with self.assertRaises(ValueError): diagnostics.PrivateJournal(root/'public'/'evidence')

if __name__ == '__main__': unittest.main()
