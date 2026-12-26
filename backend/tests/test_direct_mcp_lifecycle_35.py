"""Recovery controls cannot be invoked by model-generated view_cart arguments."""
import unittest
from unittest.mock import AsyncMock
from backend import genie


class RecoveryToolGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_model_cannot_reconcile_or_probe_operation(self):
        for args in ({'operation_id':'synthetic_operation_0001'},
                     {'operation_id':'synthetic_operation_0001','reconcile':True}, {'reconcile':True}):
            mcp=object()
            result=await genie.execute_tool(mcp,'view_cart',args)
            self.assertEqual(result['status'],'REJECTED')
