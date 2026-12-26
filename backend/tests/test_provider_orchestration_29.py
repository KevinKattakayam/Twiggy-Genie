"""Synthetic provider-call orchestration; no network or real model inference."""
import asyncio
import unittest
from backend import provider_orchestration as o


class Failed(Exception):
    def __init__(self,classification):self.classification=classification


class ProviderOrchestrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_pre_mutation_fallback_and_no_replay_after_tool(self):
        calls=[]
        async def primary():calls.append('primary');raise Failed('rate_limit')
        async def secondary():calls.append('secondary');return 'synthetic'
        adapters=[o.Adapter('first','model',frozenset({'tools'}),primary),o.Adapter('second','model',frozenset({'tools'}),secondary)]
        result=await o.choose(adapters,frozenset({'tools'}),o.ExecutionState.PRE_MUTATION,o.Budget.start(),fallback_errors=frozenset({'rate_limit'}))
        self.assertEqual(result,('second','model','synthetic'));self.assertEqual(calls,['primary','secondary'])
        for state,dispatched in ((o.ExecutionState.PRE_MUTATION,True),(o.ExecutionState.UNKNOWN_MUTATION_OUTCOME,False),
                                 (o.ExecutionState.CONFIRMED_COMMITTED,False)):
            calls.clear()
            with self.assertRaises(Failed):await o.choose(adapters,frozenset({'tools'}),state,o.Budget.start(),tool_dispatched=dispatched,fallback_errors=frozenset({'rate_limit'}))
            self.assertEqual(calls,['primary'])

    async def test_capability_attempt_deadline_and_cancellation(self):
        async def success():return 'ok'
        with self.assertRaises(o.Incompatible):
            await o.choose([o.Adapter('x','m',frozenset(),success)],frozenset({'tools'}),o.ExecutionState.READ_ONLY,o.Budget.start())
        now=[1.0];budget=o.Budget.start(seconds=1,clock=lambda:now[0]);now[0]=2
        with self.assertRaises(o.Exhausted):await o.choose([o.Adapter('x','m',frozenset(),success)],frozenset(),o.ExecutionState.READ_ONLY,budget)
        budget=o.Budget.start(attempts=1);budget.remaining_attempts=0
        with self.assertRaises(o.Exhausted):await o.choose([o.Adapter('x','m',frozenset(),success)],frozenset(),o.ExecutionState.READ_ONLY,budget)
        async def cancelled():raise asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await o.choose([o.Adapter('x','m',frozenset(),cancelled)],frozenset(),o.ExecutionState.READ_ONLY,o.Budget.start())
