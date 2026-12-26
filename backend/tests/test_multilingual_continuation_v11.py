import json
import unittest
import asyncio
import os
from contextlib import closing
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from backend import multilingual_continuation_v11 as continuation
from backend.request_intelligence import Requirement, RequestState, apply_draft_edits
from backend import genie, request_store
from backend.dev_api import connect
from backend.tests import test_customer_preferences as fixture


def req(field, value):
    return Requirement(field=field, value=value, scope='request', source='conversation',
                       revision=1, review='unreviewed')


def response(proposals, clarifications=None, name='propose_customer_requirements'):
    return ({'role': 'assistant', 'tool_calls': [{'type': 'function', 'function': {
        'name': name, 'arguments': json.dumps({'requirements': proposals,
                                               'clarifications': clarifications or []})}}]}, {})


class MultiTurnReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = RequestState(revision=1, requirements=[req('quantity', 2),
            req('allergens', ['peanut']), req('max_spice_level', 2)])

    async def test_reviewed_correction_preserves_unmentioned_safety_constraints(self):
        calls = []
        async def complete(messages, tools):
            calls.append((messages, tools))
            return response([{'field': 'quantity', 'value': 3, 'evidence': 'teen', 'action': 'replace'}])
        review = await continuation.interpret('quantity teen karo', self.state, complete)
        self.assertEqual(review['authorization'], 'NOT_GRANTED')
        self.assertEqual(review['review_items'][0]['previous_value'], 2)
        self.assertIn('peanut', calls[0][0][2]['content'])
        self.assertEqual([t['function']['name'] for t in calls[0][1]], ['propose_customer_requirements'])
        self.assertEqual(self.state.revision, 1)
        batch = continuation.reviewed_batch(self.state, review, [0])
        updated = apply_draft_edits(self.state, batch)
        self.assertEqual({r.field: r.value for r in updated.requirements},
                         {'quantity': 3, 'allergens': ['peanut'], 'max_spice_level': 2})
        with self.assertRaises(ValueError):
            continuation.reviewed_batch(updated, review, [0])

    async def test_no_commerce_tool_or_ungrounded_correction(self):
        async def commerce(messages, tools):
            return response([], name='place_order')
        with self.assertRaises(ValueError):
            await continuation.interpret('order mat karo', self.state, commerce)
        async def invented(messages, tools):
            return response([{'field': 'allergens', 'value': ['peanut'], 'evidence': 'not present', 'action': 'remove'}])
        with self.assertRaises(ValueError):
            await continuation.interpret('khana dikhao', self.state, invented)

    async def test_absent_target_and_duplicate_edit_rejected(self):
        async def absent(messages, tools):
            return response([{'field': 'cuisine', 'value': 'Indian', 'evidence': 'Indian', 'action': 'replace'}])
        with self.assertRaises(ValueError):
            await continuation.interpret('Indian', self.state, absent)
        async def duplicate(messages, tools):
            return response([{'field': 'quantity', 'value': 3, 'evidence': 'teen', 'action': 'replace'},
                             {'field': 'quantity', 'value': 4, 'evidence': 'chaar', 'action': 'replace'}])
        with self.assertRaises(ValueError):
            await continuation.interpret('teen ya chaar', self.state, duplicate)

    async def test_explicit_ambiguity_blocks_reviewed_edits(self):
        async def ambiguous(messages, tools):
            return response([{'field':'quantity','value':3,'evidence':'teen','action':'replace'}], ['reference'])
        review=await continuation.interpret('usko teen karo',self.state,ambiguous)
        self.assertEqual(review['provider_clarifications'],['reference'])
        with self.assertRaises(ValueError):
            continuation.reviewed_batch(self.state,review,[0])


class IntegratedFollowupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.PreferencesTest.setUp(self)
        self.request = Request({'type':'http','method':'POST','scheme':'http','path':'/',
                                'query_string':b'','headers':[]})
        self.owner = {'uid':1,'lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW','expires_at':9999999999}
        self.original = RequestState(revision=1, requirements=[req('quantity',2),req('allergens',['soy']),
                                                               req('max_spice_level',2)])
        self.request_id = request_store.create(self.db,1,self.original)['request_id']

    def tearDown(self):
        fixture.PreferencesTest.tearDown(self)

    async def test_metered_followup_review_and_revision_conflict(self):
        async def provider(http,key,model,messages,tools):
            self.assertIn('soy', messages[2]['content'])
            return response([{'field':'quantity','value':3,'evidence':'teen','action':'replace'}])
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'), \
             patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner), \
             patch.object(genie,'resilient_groq_complete',side_effect=provider), \
             patch.dict(os.environ,{'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'synthetic-test-key','GROQ_MODEL':'synthetic-test-model'}):
            draft=await genie.multilingual_interpret(genie.MultilingualInterpretation(message='teen karo',request_id=self.request_id),self.request,'1','owner-session')
            # Follow-up review cannot be converted into a new arbitrary initial draft.
            with self.assertRaises(HTTPException):
                await genie.multilingual_review(genie.MultilingualReview(review_id=draft['review_id'],requirements=[]),self.request,'1','owner-session')
            result=await genie.multilingual_followup_review(genie.MultilingualFollowupReview(review_id=draft['review_id'],approved_indices=[0]),self.request,'1','owner-session')
            self.assertFalse(result['selection_authorized']);self.assertFalse(result['cart_changed'])
            self.assertEqual({x['field']:x['value'] for x in result['state']['requirements']},
                             {'quantity':3,'allergens':['soy'],'max_spice_level':2})
            draft=await genie.multilingual_interpret(genie.MultilingualInterpretation(message='teen karo',request_id=self.request_id),self.request,'1','owner-session')
            request_store.edit_draft(self.db,1,self.request_id,{'expected_revision':2,'edits':[{'operation':'replace','field':'quantity','value':4}]})
            with self.assertRaises(HTTPException) as rejected:
                await genie.multilingual_followup_review(genie.MultilingualFollowupReview(review_id=draft['review_id'],approved_indices=[0]),self.request,'1','owner-session')
            self.assertEqual(rejected.exception.status_code,409)
        with closing(connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM provider_attempts_v1').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM cart_items').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)

    async def test_account_change_invalidates_followup_transaction(self):
        async def provider(http,key,model,messages,tools):
            return response([{'field':'quantity','value':3,'evidence':'teen','action':'replace'}])
        with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'), \
             patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner), \
             patch.object(genie,'resilient_groq_complete',side_effect=provider), \
             patch.dict(os.environ,{'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'synthetic-test-key','GROQ_MODEL':'synthetic-test-model'}):
            draft=await genie.multilingual_interpret(genie.MultilingualInterpretation(message='teen karo',request_id=self.request_id),self.request,'1','owner-session')
            with connect(self.db) as db: db.execute('UPDATE users SET allergens=? WHERE id=1',('['+'"peanut"'+']',))
            with self.assertRaises(HTTPException) as rejected:
                await genie.multilingual_followup_review(genie.MultilingualFollowupReview(review_id=draft['review_id'],approved_indices=[0]),self.request,'1','owner-session')
            self.assertEqual(rejected.exception.status_code,409)
            self.assertEqual(request_store.read(self.db,1,self.request_id)['revision'],1)


if __name__ == '__main__':
    unittest.main()
