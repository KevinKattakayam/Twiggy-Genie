"""Bounded chat context; no external calls or production fault hooks."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from backend import genie,provider_orchestration,workflow_context


class WorkflowContextTest(unittest.IsolatedAsyncioTestCase):
    async def test_shared_admission_and_actual_usage(self):
        now=[0.0];ctx=workflow_context.Workflow.start(17,seconds=2,mcp_calls=1,clock=lambda:now[0])
        token=workflow_context.CURRENT.set(ctx)
        try:
            session=SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(isError=False,structuredContent={'status':'OK','data':{}})))
            self.assertEqual((await genie.call(session,'view_cart',{}))['status'],'OK')
            self.assertEqual(ctx.mutation_state,'READ_ONLY')
            with self.assertRaises(provider_orchestration.Exhausted):await genie.call(session,'view_cart',{})
            self.assertEqual(session.call_tool.await_count,1)
            ctx.record_usage({'prompt_tokens':3,'completion_tokens':2},'prompt_tokens','completion_tokens')
            ctx.record_usage({},'prompt_tokens','completion_tokens')
            self.assertEqual((ctx.usage_input,ctx.usage_output,ctx.usage_missing),(3,2,True))
        finally:workflow_context.CURRENT.reset(token)

    async def test_unknown_write_fences_other_writes_but_not_reads(self):
        ctx=workflow_context.Workflow.start(17)
        token=workflow_context.CURRENT.set(ctx)
        try:
            session=SimpleNamespace(call_tool=AsyncMock(side_effect=[TimeoutError(),SimpleNamespace(isError=False,structuredContent={'status':'OK'})]))
            with self.assertRaises(TimeoutError):await genie.call(session,'add_to_cart',{})
            self.assertEqual(ctx.mutation_state,'UNKNOWN_MUTATION_OUTCOME')
            with self.assertRaises(provider_orchestration.Exhausted):await genie.call(session,'add_to_cart',{})
            self.assertEqual((await genie.call(session,'view_cart',{}))['status'],'OK')
            self.assertEqual(ctx.mutation_state,'UNKNOWN_MUTATION_OUTCOME')
            self.assertEqual(session.call_tool.await_count,2)
        finally:workflow_context.CURRENT.reset(token)

    def test_expired_deadline_prevents_tool_dispatch(self):
        now=[0.0];ctx=workflow_context.Workflow.start(17,seconds=1,clock=lambda:now[0]);now[0]=1
        with self.assertRaises(provider_orchestration.Exhausted):ctx.admit_tool('add_to_cart')
        self.assertEqual(ctx.mutation_state,'PRE_MUTATION')

    def test_validated_server_configuration(self):
        from unittest.mock import patch
        with patch.dict('os.environ',{'TWIGGY_WORKFLOW_MCP_CALLS':'2','TWIGGY_WORKFLOW_PROVIDER_ATTEMPTS':'1'}):
            ctx=workflow_context.Workflow.start(17)
            self.assertEqual((ctx.remaining_mcp_calls,ctx.provider_budget.remaining_attempts),(2,1))
        with patch.dict('os.environ',{'TWIGGY_WORKFLOW_SECONDS':'0'}):
            with self.assertRaises(ValueError):workflow_context.Workflow.start(17)

    def test_optional_observed_token_limit_is_conservative(self):
        ctx=workflow_context.Workflow.start(17,observed_token_limit=10)
        ctx.record_usage({'prompt':3,'completion':2},'prompt','completion')
        ctx.check_observed_token_limit()
        ctx.record_usage({'prompt':4,'completion':1},'prompt','completion')
        with self.assertRaises(provider_orchestration.Exhausted):ctx.admit_tool('add_to_cart')
        self.assertEqual(ctx.mutation_state,'PRE_MUTATION')
        unknown=workflow_context.Workflow.start(17,observed_token_limit=100)
        unknown.record_usage({},'prompt','completion')
        with self.assertRaises(provider_orchestration.Exhausted):unknown.admit_tool('view_cart')
        for bad in (0,-1,True,10000001):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                workflow_context.Workflow.start(17,observed_token_limit=bad)

    def test_default_does_not_restrict_missing_usage(self):
        from unittest.mock import patch
        with patch.dict('os.environ',{},clear=True):
            ctx=workflow_context.Workflow.start(17)
        ctx.record_usage({},'prompt','completion')
        self.assertIsNone(ctx.observed_token_limit)
        ctx.check_observed_token_limit()

    def test_token_limit_diagnostic_has_only_bounded_status(self):
        from backend import diagnostics
        records=[];marker=diagnostics.COLLECTOR.set(records)
        try:
            ctx=workflow_context.Workflow.start(17,observed_token_limit=5)
            ctx.record_usage({'prompt':3,'completion':2},'prompt','completion')
            with self.assertRaises(provider_orchestration.Exhausted):ctx.check_observed_token_limit()
        finally:diagnostics.COLLECTOR.reset(marker)
        self.assertEqual(records,[{'event':'workflow_token_admission','status':'limit_reached'}])

    def test_estimated_admission_reserves_output_and_rejects_unknown_usage(self):
        payload={'x':'123'}  # Eleven UTF-8 bytes in compact JSON.
        ctx=workflow_context.Workflow.start(17,estimated_token_limit=15,estimate_bytes_per_token=1,reserved_output_tokens=4)
        ctx.admit_provider_request(payload,1000)
        self.assertEqual(ctx.pre_dispatch_reservations,1)
        ctx.record_usage({'prompt':1,'completion':0},'prompt','completion')
        with self.assertRaises(provider_orchestration.Exhausted):ctx.admit_provider_request(payload,1000)
        self.assertEqual(ctx.pre_dispatch_reservations,1)
        unknown=workflow_context.Workflow.start(17,estimated_token_limit=100,reserved_output_tokens=4)
        unknown.record_usage({},'prompt','completion')
        with self.assertRaises(provider_orchestration.Exhausted):unknown.admit_provider_request({},1000)
        with self.assertRaises(provider_orchestration.Exhausted):unknown.admit_tool('add_to_cart')

    def test_estimate_configuration_is_validated(self):
        from unittest.mock import patch
        with patch.dict('os.environ',{'TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT':'10000',
             'TWIGGY_WORKFLOW_ESTIMATE_BYTES_PER_TOKEN':'4','TWIGGY_WORKFLOW_RESERVED_OUTPUT_TOKENS':'1024'}):
            ctx=workflow_context.Workflow.start(17)
            self.assertEqual((ctx.estimated_token_limit,ctx.estimate_bytes_per_token,ctx.reserved_output_tokens),(10000,4,1024))
        for kwargs in ({'estimated_token_limit':0},{'estimate_bytes_per_token':17},{'reserved_output_tokens':1025},
                       {'estimated_token_limit':True},{'reserved_output_tokens':True}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):workflow_context.Workflow.start(17,**kwargs)

    def test_predispatch_diagnostic_excludes_request_content(self):
        from backend import diagnostics
        records=[];marker=diagnostics.COLLECTOR.set(records)
        try:
            ctx=workflow_context.Workflow.start(17,estimated_token_limit=1,reserved_output_tokens=1)
            with self.assertRaises(provider_orchestration.Exhausted):
                ctx.admit_provider_request({'messages':['private fixture text']},1024)
        finally:diagnostics.COLLECTOR.reset(marker)
        self.assertEqual(records,[{'event':'workflow_token_admission','status':'estimate_limit'}])
