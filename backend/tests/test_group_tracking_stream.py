"""Status stream rechecks authority and limits its public output."""
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from backend import group_tracking_stream as tracking


class GroupTrackingStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_stream_rechecks_authority_and_emits_changes(self):
        request = type('Request', (), {'is_disconnected': AsyncMock(return_value=False)})()
        with patch.object(tracking.genie, 'group_authorized_call', side_effect=[
            {'state':'PLACED', 'private':'not public'}, {'state':'ACCEPTED'}, {'state':'DELIVERED'}]) as read, \
             patch.object(tracking, '_wait', new=AsyncMock()):
            response = await tracking._stream('group', 'order', request, 'session', False)
            data = ''.join([chunk async for chunk in response.body_iterator])
        self.assertEqual(read.call_count, 3)
        self.assertEqual(data.count('event: status'), 3)
        self.assertNotIn('not public', data)
        self.assertIn('DELIVERED', data)

    async def test_partition_progress_pushes_even_when_group_state_is_unchanged(self):
        request = type('Request', (), {'is_disconnected': AsyncMock(return_value=False)})()
        def order(state, first):
            return {'state':state,'restaurant_orders':[
                {'restaurant_id':'a','state':first},{'restaurant_id':'b','state':state}]}
        with patch.object(tracking.genie,'group_authorized_call',side_effect=[
            order('ACCEPTED','ACCEPTED'), order('ACCEPTED','PREPARING'), order('DELIVERED','DELIVERED')]), \
             patch.object(tracking,'_wait',new=AsyncMock()):
            response = await tracking._stream('group','order',request,'session',False)
            data = ''.join([chunk async for chunk in response.body_iterator])
        self.assertEqual(data.count('event: status'),3)
        self.assertIn('PREPARING',data)

    async def test_revoked_session_stops_the_stream(self):
        request = type('Request', (), {'is_disconnected': AsyncMock(return_value=False)})()
        with patch.object(tracking.genie, 'group_authorized_call', side_effect=[
            {'order':{'state':'PLACED'}}, HTTPException(401, 'revoked')]), \
             patch.object(tracking, '_wait', new=AsyncMock()):
            response = await tracking._stream('group', 'checkout', request, 'session', True)
            data = ''.join([chunk async for chunk in response.body_iterator])
        self.assertEqual(data.count('event: status'), 1)
        self.assertIn('event: error', data)
        self.assertNotIn('revoked', data)

    async def test_unauthorized_and_disconnected_clients(self):
        request = type('Request', (), {'is_disconnected': AsyncMock(return_value=True)})()
        with patch.object(tracking.genie, 'group_authorized_call', side_effect=HTTPException(409)):
            with self.assertRaises(HTTPException):
                await tracking._stream('group', 'order', request, 'wrong-user', False)
        with patch.object(tracking.genie, 'group_authorized_call', return_value={'state':'PLACED'}) as read:
            response = await tracking._stream('group', 'order', request, 'session', False)
            self.assertEqual([chunk async for chunk in response.body_iterator], [])
            self.assertEqual(read.call_count, 1)
