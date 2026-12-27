"""Groq protocol tests with HTTPX MockTransport. No live provider is called."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend import diagnostics, genie, groq


def tool_call(name, arguments, call_id):
    return {
        'id': call_id, 'type': 'function',
        'function': {'name': name, 'arguments': arguments},
    }


def reply(*calls, text=None):
    message = {'role': 'assistant', 'content': text}
    if calls:
        message['tool_calls'] = calls
    return httpx.Response(200, json={
        'choices': [{'message': message, 'finish_reason': 'tool_calls' if calls else 'stop'}],
        'usage': {'prompt_tokens': 20, 'completion_tokens': 5},
    })


class GroqTest(unittest.IsolatedAsyncioTestCase):
    async def test_stream_rejection_records_only_bounded_protocol_metadata(self):
        payload={'choices':[{'index':0,'delta':{'content':'private fragment'},'finish_reason':'length'}]}
        body=('data: '+json.dumps(payload)+'\n\ndata: [DONE]\n\n').encode()
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield body
        records=[]
        marker=diagnostics.COLLECTOR.set(records)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=Stream()))) as client:
                with self.assertRaises(groq.GroqError):
                    await groq.complete_stream(client,'private-key','model',[],[],AsyncMock())
        finally:
            diagnostics.COLLECTOR.reset(marker)
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]['stage'],'terminal')
        self.assertEqual(records[0]['finish_reason'],'length')
        self.assertTrue(records[0]['terminal_marker'])
        self.assertEqual(records[0]['frame_count'],1)
        self.assertNotIn('private',json.dumps(records))

    async def test_durable_terminal_malformed_stream_recovers_once_before_mutation(self):
        import sqlite3,tempfile
        from pathlib import Path
        from backend import workflow_context
        from backend.tests.test_durable_provider_attempts import _lease_migration
        from backend.tests.test_provider_stream_v36 import Pieces,frame
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'db')
            sqlite3.connect(path).close()
            _lease_migration(path)
            execution=workflow_context.Workflow.start(1,estimated_token_limit=100000,reserved_output_tokens=100)
            execution.journal_path=path
            execution.journal_session='fixture-session'
            marker=workflow_context.CURRENT.set(execution)
            requests=[]
            def handler(request):
                body=json.loads(request.content)
                requests.append(body)
                if body.get('stream'):
                    usage=('data: '+json.dumps({'choices':[],'usage':{'prompt_tokens':12,'completion_tokens':3}})+'\n\n').encode()
                    fragment={'tool_calls':[{'index':0,'id':'partial','type':'function',
                        'function':{'name':'add_to_cart','arguments':'{\"dish_id\":'}}]}
                    return httpx.Response(200,stream=Pieces([frame(fragment,'length'),usage,b'data: [DONE]\n\n']))
                return reply(text='Please choose a dish.')
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])),call_tool=AsyncMock())
            try:
                with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-recovery','TWIGGY_GROQ_STREAMING':'1'}), \
                     patch.object(genie.httpx,'AsyncClient',return_value=client):
                    events=[item async for item in genie.groq_turn('Hello',{'history':[],'token':'fixture'},mcp)]
                execution.finish_journal()
            finally:
                workflow_context.CURRENT.reset(marker)
            self.assertEqual(len(requests),2)
            self.assertTrue(requests[0]['stream'])
            self.assertNotIn('stream',requests[1])
            mcp.call_tool.assert_not_awaited()
            self.assertIn('Please choose a dish.',''.join(data.get('text','') for kind,data in events if kind=='text'))
            with sqlite3.connect(path) as db:
                states=db.execute('SELECT state,reported_input,reported_output FROM provider_attempts_v1 ORDER BY rowid').fetchall()
            self.assertEqual(states,[('REPORTED',12,3),('REPORTED',20,5)])

    async def test_stream_recovery_never_retries_429_partial_or_visible_output(self):
        from backend.tests.test_provider_stream_v36 import Pieces,frame
        for name,response in (
            ('rate',httpx.Response(429,headers={'retry-after':'30'})),
            ('partial',httpx.Response(200,stream=Pieces([frame({},'length')]))),
            ('no_journal',httpx.Response(200,stream=Pieces([
                frame({},'length'),
                b'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":3}}\n\n',
                b'data: [DONE]\n\n']))),
            ('visible',httpx.Response(200,stream=Pieces([
                frame({'content':'A provisional answer with detail. '*10}),
                frame({},'length'),
                ('data: '+json.dumps({'choices':[],'usage':{'prompt_tokens':12,'completion_tokens':3}})+'\n\n').encode(),
                b'data: [DONE]\n\n']))),
        ):
            with self.subTest(name=name):
                requests=[]
                def handler(request):
                    requests.append(request)
                    return response
                client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
                mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
                with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-'+name,'TWIGGY_GROQ_STREAMING':'1'}), \
                     patch.object(genie.httpx,'AsyncClient',return_value=client):
                    events=[item async for item in genie.groq_turn('Hello',{'history':[],'token':'fixture'},mcp)]
                self.assertEqual(len(requests),1)
                self.assertTrue(any(kind=='error' for kind,_ in events))

    async def test_durable_recovery_respects_attempts_unknown_usage_and_mutation_state(self):
        import sqlite3,tempfile
        from pathlib import Path
        from backend import workflow_context
        from backend.tests.test_durable_provider_attempts import _lease_migration
        from backend.tests.test_provider_stream_v36 import Pieces,frame
        for name in ('attempt_limit','unknown_usage','prior_mutation'):
            with self.subTest(name=name),tempfile.TemporaryDirectory() as tmp:
                path=str(Path(tmp)/'db')
                sqlite3.connect(path).close()
                _lease_migration(path)
                execution=workflow_context.Workflow.start(1,attempts=1 if name=='attempt_limit' else 3)
                execution.journal_path=path
                execution.journal_session='fixture-session'
                if name=='prior_mutation':
                    execution.mutation_state='UNKNOWN_MUTATION_OUTCOME'
                marker=workflow_context.CURRENT.set(execution)
                requests=[]
                usage=('data: '+json.dumps({'choices':[],'usage':{'prompt_tokens':12,'completion_tokens':3}})+'\n\n').encode()
                pieces=[frame({},'length')]
                if name!='unknown_usage':pieces.extend([usage,b'data: [DONE]\n\n'])
                def handler(request):
                    requests.append(request)
                    return httpx.Response(200,stream=Pieces(pieces))
                client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
                mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
                try:
                    with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-'+name,'TWIGGY_GROQ_STREAMING':'1'}), \
                         patch.object(genie.httpx,'AsyncClient',return_value=client):
                        events=[item async for item in genie.groq_turn('Hello',{'history':[],'token':'fixture'},mcp)]
                finally:
                    workflow_context.CURRENT.reset(marker)
                self.assertEqual(len(requests),1)
                self.assertTrue(any(kind=='error' for kind,_ in events))
                with sqlite3.connect(path) as db:
                    states=db.execute('SELECT state FROM provider_attempts_v1').fetchall()
                self.assertEqual(states,[('USAGE_UNKNOWN' if name=='unknown_usage' else 'REPORTED',)])

    async def test_estimated_budget_stops_before_provider_dispatch(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,estimated_token_limit=1,reserved_output_tokens=1)
        marker=workflow_context.CURRENT.set(ctx);calls=AsyncMock()
        try:events,requests,_=await self.run_turn([],message='Find dal rice',call=calls)
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(requests,[]);calls.assert_not_awaited()
        self.assertEqual(ctx.pre_dispatch_reservations,0)
        self.assertTrue(any(kind=='error' and 'budget' in data['message'] for kind,data in events))

    async def test_configured_output_reservation_reaches_provider_request(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,estimated_token_limit=100000,reserved_output_tokens=32)
        marker=workflow_context.CURRENT.set(ctx)
        try:events,requests,_=await self.run_turn([reply(text='A synthetic answer.')],message='Hello')
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(len(requests),1)
        self.assertEqual(requests[0]['max_completion_tokens'],32)
        self.assertEqual(ctx.pre_dispatch_reservations,1)
        self.assertTrue(any(kind=='text' for kind,_ in events))

    async def test_observed_token_limit_stops_model_tool_before_dispatch(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,observed_token_limit=25)
        marker=workflow_context.CURRENT.set(ctx); calls=AsyncMock()
        try:
            events,requests,metrics=await self.run_turn(
                [reply(tool_call('add_to_cart','{"dish_id":"d4","quantity":1}','limited'))],
                message='Find dal rice',call=calls)
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(len(requests),1)
        self.assertEqual(metrics,{'input_tokens':20,'output_tokens':5})
        calls.assert_not_awaited()
        self.assertEqual(ctx.mutation_state,'PRE_MUTATION')
        self.assertTrue(any(kind=='error' and 'token limit' in data['message'] for kind,data in events))

    async def test_observed_token_limit_rejects_unreported_usage(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,observed_token_limit=100)
        marker=workflow_context.CURRENT.set(ctx);calls=AsyncMock()
        payload=reply(tool_call('add_to_cart','{"dish_id":"d4","quantity":1}','unknown')).json()
        payload.pop('usage')
        try:
            events,requests,_=await self.run_turn([httpx.Response(200,json=payload)],message='Find dal rice',call=calls)
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(len(requests),1);calls.assert_not_awaited()
        self.assertTrue(ctx.usage_missing)
        self.assertTrue(any(kind=='error' and 'usage was unavailable' in data['message'] for kind,data in events))

    async def test_token_limit_after_confirmed_write_does_not_repeat_it(self):
        from backend import workflow_context
        ctx=workflow_context.Workflow.start(17,observed_token_limit=50)
        marker=workflow_context.CURRENT.set(ctx)
        tool=AsyncMock(side_effect=[{'status':'OK','data':{'cart_version':1,'constraints':{
            'budget_source':'profile_default','request_allergens':[],'max_eta_minutes':None}}},
            {'status':'OK','data':{}}])
        try:
            with patch('backend.cart_lifecycle.prepare'),patch('backend.cart_lifecycle.dispatch'), \
                 patch('backend.cart_lifecycle.reconcile',return_value={'status':'COMMITTED'}):
                events,requests,_=await self.run_turn([
                    reply(tool_call('add_to_cart','{"dish_id":"dal"}','first')),
                    reply(tool_call('add_to_cart','{"dish_id":"dal"}','second'))],call=tool)
        finally:workflow_context.CURRENT.reset(marker)
        self.assertEqual(len(requests),2)
        self.assertEqual([row.args[1] for row in tool.await_args_list],['view_cart','add_to_cart'])
        self.assertIn('An earlier cart update succeeded',events[-1][1]['message'])
        self.assertIn('token limit',events[-1][1]['message'])

    def test_multiple_explicit_slot_quantities_are_resolved_by_clause(self):
        slots=[{'id':'a'},{'id':'b'}]
        first=genie.meal_intent.Edit(expected_revision=0,operation='set_quantity',slot_id='a',quantity=2)
        second=genie.meal_intent.Edit(expected_revision=0,operation='set_quantity',slot_id='b',quantity=3)
        self.assertTrue(genie.meal_reference_matches('Set the first meal to two and the second meal to three',first,slots))
        self.assertTrue(genie.meal_reference_matches('Set the first meal to two and the second meal to three',second,slots))
        wrong=genie.meal_intent.Edit(expected_revision=0,operation='set_quantity',slot_id='b',quantity=2)
        self.assertFalse(genie.meal_reference_matches('Set the first meal to two and the second meal to three',wrong,slots))
        self.assertFalse(genie.meal_reference_matches('Add two more to the first meal and three more to the second meal',first,slots))

    async def test_model_cannot_approve_a_review(self):
        calls=AsyncMock()
        events, requests, _=await self.run_turn([
            reply(tool_call('approve_proposal','{"proposal_id":"invented"}','deny')),
            reply(text='Done.')], message='Approve that proposal',call=calls)
        calls.assert_not_awaited()
        self.assertNotIn('approve_proposal',{t['function']['name'] for t in requests[0]['tools']})
        self.assertTrue(any(kind=='tool_completed' and data['status']=='REJECTED' for kind,data in events))

    async def test_model_basket_cannot_drop_new_restrictions(self):
        session={'uid':7,'history':[],'token':'private-mcp-credential'}
        state={'revision':1,'slots':[{'id':'a','quantity':1,'dish_id':None,'locked':False}]}
        with patch.object(genie.meal_intent,'read',return_value=state),patch.object(genie.proposals,'create') as create:
            events,_,_=await self.run_turn([reply(tool_call('review_meal_basket','{"action":"repair"}','blocked'))],
                message='Repair my meals without dairy.',session=session)
        create.assert_not_called()
        self.assertFalse(any(kind=='meal_basket_review' for kind,_ in events))
        self.assertIn('requested restrictions', ''.join(data.get('text','') for kind,data in events if kind=='text'))

    async def test_model_basket_does_not_guess_unrecognized_target_or_preference(self):
        for message in ('Repair my basket, I dislike paneer.','What if I needed a basket?', 'Swap the unavailable curry.'):
            with self.subTest(message=message):
                session={'uid':7,'history':[],'token':'private-mcp-credential'}
                state={'revision':1,'slots':[{'id':'a','quantity':1,'dish_id':None,'locked':False}]}
                with patch.object(genie.meal_intent,'read',return_value=state),patch.object(genie.proposals,'create') as create:
                    events,_,_=await self.run_turn([reply(tool_call('review_meal_basket','{"action":"repair"}','blocked'))],
                        message=message,session=session)
                create.assert_not_called()
                self.assertFalse(any(kind=='meal_basket_review' for kind,_ in events))

    async def test_mock_multi_meal_batch_requires_explicit_review(self):
        session={'uid':7,'history':[],'token':'private-mcp-credential'}
        state={'revision':0,'slots':[]}
        raw=json.dumps({'operations':[{'operation':'add_slot','slot_id':'a','quantity':1},
             {'operation':'set_requirements','slot_id':'a','requirements':{'diet':'jain'}},
             {'operation':'add_slot','slot_id':'b','quantity':2}], 'budget_paise':90000,'request_allergens':['peanut']})
        proposed={'revision':0,'slots':[{'id':'a'},{'id':'b'}],'cart_version':0,'budget_paise':90000,'request_allergens':['peanut']}
        with patch.object(genie.meal_intent,'read',return_value=state), patch.object(genie.meal_intent,'batch',return_value=proposed) as batch:
            events, requests, _=await self.run_turn([reply(tool_call('review_meal_batch',raw,'m1'))],
                message='Find two meals, including a Jain meal, under 900 for the whole order without peanuts',
                session=session,call=AsyncMock(return_value={'status':'OK','data':{'cart_version':0}}))
        self.assertFalse(batch.call_args.kwargs['apply'])
        self.assertIn('use the batch tool for multiple edits',str(requests[0]['messages']))
        review=next(data for kind,data in events if kind=='meal_batch_review')
        self.assertEqual(review['after']['budget_paise'],90000)
        self.assertIn('batch',session['meal_operation_review'])

    async def test_invalid_inline_batch_is_rejected_before_review_with_safe_reason(self):
        session={'uid':7,'history':[],'token':'private-mcp-credential'}
        state={'revision':0,'slots':[]}
        raw=json.dumps({'operations':[{'operation':'add_slot','quantity':1,'requirements':{'diet':'not-a-diet'}}]})
        rows=[];token=diagnostics.COLLECTOR.set(rows)
        try:
            with patch.object(genie.meal_intent,'read',return_value=state), patch.object(genie.meal_intent,'batch') as batch:
                events, _, _=await self.run_turn([reply(tool_call('review_meal_batch',raw,'bad'))],
                    message='Plan my meals',session=session,call=AsyncMock(return_value={'status':'OK','data':{'cart_version':0}}))
                batch.assert_not_called()
        finally: diagnostics.COLLECTOR.reset(token)
        self.assertNotIn('meal_operation_review',session)
        self.assertFalse(any(kind=='meal_batch_review' for kind,_ in events))
        rejection=next(x for x in rows if x.get('event')=='meal_review_validation')
        self.assertEqual((rejection['stage'],rejection['reason'],rejection['field']),('operation','unsupported_diet','requirements.diet'))
        self.assertNotIn('not-a-diet',json.dumps(rows))

    async def test_mock_model_meal_change_is_reviewed_not_applied(self):
        session={'uid':7,'history':[],'token':'private-mcp-credential'}
        state={'revision':4,'slots':[{'id':'one','quantity':1,'dish_id':None,'locked':False},
                                     {'id':'two','quantity':1,'dish_id':None,'locked':False}]}
        with patch.object(genie.meal_intent,'read',return_value=state), patch.object(genie.meal_intent,'edit') as edit, \
             patch.object(genie.meal_intent,'reconciliation',return_value={'status':'NONE'}):
            events, requests, _ = await self.run_turn([reply(tool_call('review_meal_change',
                '{"operation":"set_quantity","slot_id":"one","quantity":2}','m1'))],
                message='Make the first meal two portions',session=session)
        edit.assert_not_called()
        self.assertIn('review_meal_change',{t['function']['name'] for t in requests[0]['tools']})
        review=next(data for kind,data in events if kind=='meal_operation_review')
        self.assertEqual((review['edit']['slot_id'],review['edit']['expected_revision']),('one',4))
        self.assertEqual(session['meal_operation_review']['review_id'],review['review_id'])

    async def test_mock_model_cannot_guess_ambiguous_meal(self):
        session={'uid':7,'history':[],'token':'private-mcp-credential'}
        state={'revision':4,'slots':[{'id':'one','quantity':1,'dish_id':None,'locked':False},
                                     {'id':'two','quantity':1,'dish_id':None,'locked':False}]}
        with patch.object(genie.meal_intent,'read',return_value=state), patch.object(genie.meal_intent,'edit') as edit:
            events, _, _=await self.run_turn([reply(tool_call('review_meal_change',
                '{"operation":"set_quantity","slot_id":"one","quantity":2}','m1'))],
                message='Make that meal two portions',session=session)
        edit.assert_not_called()
        self.assertNotIn('meal_operation_review',session)
        self.assertIn('Which meal', ''.join(data.get('text','') for kind,data in events if kind=='text'))

    async def test_mock_model_cannot_target_wrong_ordinal_or_approve(self):
        session={'uid':7,'history':[],'token':'private-mcp-credential'}
        state={'revision':4,'slots':[{'id':'one','quantity':1,'dish_id':None,'locked':False},
                                     {'id':'two','quantity':1,'dish_id':None,'locked':False}]}
        with patch.object(genie.meal_intent,'read',return_value=state), patch.object(genie.meal_intent,'edit') as edit:
            events, _, _=await self.run_turn([reply(tool_call('review_meal_change',
                '{"operation":"set_quantity","slot_id":"two","quantity":2}','m1'))],
                message='Make the first meal two portions',session=session)
        edit.assert_not_called()
        self.assertNotIn('meal_operation_review',session)
        self.assertIn('Which meal', ''.join(data.get('text','') for kind,data in events if kind=='text'))

    async def test_private_collector_observes_provider_and_tool_without_secret(self):
        records=[]
        marker=diagnostics.COLLECTOR.set(records)
        try:
            await self.run_turn([reply(tool_call('view_cart', '{}', 'call-1')), reply(text='Cart checked.')],
                message='Show my cart', call=AsyncMock(return_value={'status':'OK','data':{'items':[]}}))
        finally:
            diagnostics.COLLECTOR.reset(marker)
        self.assertTrue(any(r['event']=='provider_response' and r['configured_model']=='account-model' for r in records))
        self.assertTrue(any(r['event']=='model_tool_result' and r['tool']=='view_cart' and r['status']=='OK' for r in records))
        self.assertNotIn('test-groq-key',json.dumps(records))
        self.assertNotIn('private-mcp-credential',json.dumps(records))

    async def run_turn(self, responses, *, message='Add dal rice', session=None, call=None):
        requests = []
        responses = iter(responses)
        metrics = {}
        session = {'history': [], 'token': 'private-mcp-credential'} if session is None else session
        calls = AsyncMock() if call is None else call

        def handler(request):
            self.assertEqual(str(request.url), groq.COMPLETIONS_URL)
            self.assertTrue(request.headers.get('Authorization') == 'Bearer test-groq-key')
            self.assertNotIn(b'test-openai-key', request.content)
            self.assertNotIn(b'private-mcp-credential', request.content)
            requests.append(json.loads(request.content))
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        mcp = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[
            SimpleNamespace(name=name, description='', inputSchema={'type': 'object'})
            for name in ('view_cart', 'add_to_cart', 'place_order')
        ])))
        marker = genie.CHAT_METRICS.set(metrics)
        try:
            with patch.dict('os.environ', {'GROQ_API_KEY': 'test-groq-key',
                                            'GROQ_MODEL': 'account-model',
                                            'OPENAI_API_KEY': 'test-openai-key'}), \
                 patch.object(genie.httpx, 'AsyncClient', return_value=http), \
                 patch.object(genie, 'call', calls):
                events = [event async for event in genie.groq_turn(message, session, mcp)]
        finally:
            genie.CHAT_METRICS.reset(marker)
        return events, requests, metrics

    async def test_venue_only_request_searches_exact_name_without_mutation(self):
        search = AsyncMock(return_value={'status':'OK', 'data':{'restaurants':[]}})
        with patch.object(genie, 'execute_tool', search):
            events, requests, _ = await self.run_turn([], message='Order food from Mélange & Sons')
        self.assertEqual(requests, [])
        self.assertEqual(len(search.await_args_list), 1)
        self.assertEqual(search.await_args.args[1:], ('search_restaurants', {'restaurant_query':'mélange & sons'}))
        self.assertIn('no eligible menu options', str(events))

    async def test_tool_schema_results_history_and_usage(self):
        session = {'history': [], 'token': 'private-mcp-credential'}
        view = AsyncMock(return_value={'status': 'OK', 'data': {
            'items': [{'dish_id': 'dal', 'quantity': 1}],
            'address': 'private-test-address',
        }})
        _, requests, metrics = await self.run_turn(
            [reply(tool_call('view_cart', '{}', 'cart-1')), reply(text='One dal rice in your cart.')],
            message='What is in my cart?', session=session, call=view,
        )
        self.assertEqual(requests[0]['model'], 'account-model')
        self.assertEqual(requests[0]['max_completion_tokens'], groq.MAX_COMPLETION_TOKENS)
        self.assertEqual({t['function']['name'] for t in requests[0]['tools']}, {'view_cart', 'add_to_cart'})
        self.assertEqual(requests[1]['messages'][-2]['tool_calls'][0]['id'], 'cart-1')
        result = requests[1]['messages'][-1]
        self.assertEqual((result['role'], result['tool_call_id']), ('tool', 'cart-1'))
        self.assertNotIn('private-test-address', result['content'])
        self.assertEqual(json.loads(result['content'])['data']['items'][0]['dish_id'], 'dal')
        self.assertEqual(metrics, {'input_tokens': 40, 'output_tokens': 10})

        current = {'status': 'OK', 'data': {'cart_version': 2, 'items': [
            {'dish_id': 'dal', 'name': 'Dal rice', 'quantity': 1},
        ], 'constraints': {'budget_source': 'request', 'budget_paise': 30000,
                           'request_allergens': ['peanut'], 'max_eta_minutes': 25}}}
        edit = AsyncMock(side_effect=[current, current, current, {'status': 'OK', 'data': {}}])
        _, requests, _ = await self.run_turn(
            [reply(tool_call('add_to_cart', '{"dish_id":"dal","quantity":2,"operation":"set","budget_paise":50000}', 'edit-1')),
             reply(text='There are two portions in your cart.')],
            message='Make it two', session=session, call=edit,
        )
        self.assertEqual(requests[0]['messages'][-3]['content'], 'What is in my cart?')
        edit_args = edit.await_args.args[2]
        self.assertEqual((edit_args['quantity'], edit_args['budget_paise'], edit_args['expected_cart_version']), (2, 30000, 2))

    async def test_seeded_cart_context_with_no_model_tool_never_claims_change(self):
        cart = {'status':'OK', 'data':{'cart_version':4, 'items':[
            {'dish_id':'d4','name':'Jain dal rice','quantity':1}], 'total_paise':20000,
            'constraints':{'budget_paise':49999,'per_item_budget_paise':None,'max_eta_minutes':None},
            'profile_state':{'address':'private-test-address'}}}
        tool = AsyncMock(return_value=cart)
        events, requests, metrics = await self.run_turn(
            [reply(text='I have updated the quantity to two.')],
            message='Please change the dal rice to two.', call=tool)
        self.assertEqual(len(requests), 1)
        self.assertEqual([record.args[1] for record in tool.await_args_list], ['view_cart'])
        context = requests[0]['messages'][-1]['content']
        self.assertIn('Jain dal rice', context)
        self.assertIn('d4', context)
        self.assertNotIn('private-test-address', str(requests))
        self.assertNotIn('private-mcp-credential', str(requests))
        self.assertIn('untrusted data', context)
        text = ''.join(data['text'] for kind, data in events if kind == 'text')
        self.assertIn('could not confirm a cart update', text)
        self.assertNotIn('have updated', text)
        self.assertEqual(metrics, {'input_tokens':20, 'output_tokens':5})
        self.assertEqual([data['source'] for kind, data in events if kind == 'tool_completed'], ['application'])

    async def test_no_tool_ambiguity_remains_a_question(self):
        cart = {'status':'OK', 'data':{'cart_version':3, 'items':[
            {'dish_id':'d1','name':'Paneer bowl','quantity':1},
            {'dish_id':'d4','name':'Jain dal rice','quantity':1}], 'constraints':{}}}
        calls = AsyncMock(return_value=cart)
        events, requests, _ = await self.run_turn([reply(text='Which dish should I change?')],
                                                    message='Make it two.', call=calls)
        text = ''.join(data['text'] for kind, data in events if kind == 'text')
        self.assertIn('Which dish should I change?', text)
        self.assertIn('No cart update was confirmed.', text)
        self.assertEqual([record.args[1] for record in calls.await_args_list], ['view_cart'])
        self.assertEqual(len(requests), 1)

    async def test_seeded_cart_quantity_tool_is_revalidated(self):
        cart = {'status':'OK', 'data':{'cart_version':7, 'items':[
            {'dish_id':'d4','name':'Jain dal rice','quantity':1}], 'total_paise':20000,
            'constraints':{'budget_source':'request','budget_paise':49999,
                           'per_item_budget_paise':None,'request_allergens':['milk','peanut'],
                           'max_eta_minutes':None}}}
        updated = {'status':'OK', 'data':{'items':[{'dish_id':'d4','quantity':2}]}}
        tool = AsyncMock(side_effect=[cart, cart, cart, updated])
        events, requests, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"d4","operation":"set","quantity":2}', 'edit')),
            reply(text='The quantity is two.'),
        ], message='Please change the dal rice to two.', call=tool)
        self.assertEqual([record.args[1] for record in tool.await_args_list],
                         ['view_cart', 'view_cart', 'view_cart', 'add_to_cart'])
        self.assertEqual(tool.await_args.args[2]['expected_cart_version'], 7)
        self.assertIn('Jain dal rice', requests[0]['messages'][-1]['content'])
        completed = [data for kind, data in events if kind == 'tool_completed']
        self.assertEqual([(e['source'], e['tool'], e['status']) for e in completed],
                         [('application','view_cart','OK'), ('model','add_to_cart','OK')])

    async def test_unexpected_tool_malformed_arguments_and_duplicate_write(self):
        tool = AsyncMock(side_effect=[
            {'status': 'OK', 'data': {'cart_version': 1, 'constraints': {
                'budget_source': 'profile_default', 'request_allergens': [], 'max_eta_minutes': None,
            }}},
            {'status': 'REJECTED', 'code': 'ALLERGEN_CONFLICT'},
        ])
        events, requests, _ = await self.run_turn([
            reply(tool_call('place_order', '{}', 'forbidden'), tool_call('add_to_cart', '[]', 'invalid'),
                  tool_call('add_to_cart', '{"dish_id":"nut"}', 'edit'),
                  tool_call('add_to_cart', '{"dish_id":"nut","quantity":1,"operation":"add","expected_cart_version":7}', 'duplicate')),
            reply(text='Your order was placed successfully'),
        ], call=tool)
        self.assertEqual([request.args[1] for request in tool.await_args_list], ['view_cart', 'add_to_cart'])
        self.assertIn('ALLERGEN_CONFLICT', requests[-1]['messages'][-2]['content'])
        self.assertEqual([data['status'] for kind, data in events if kind == 'tool_completed'], ['REJECTED'] * 4)
        self.assertNotIn('placed successfully', str(events))

    async def test_provider_errors_are_safe_and_not_retried(self):
        for response, expected in [
            (httpx.Response(429, text='private-upstream-detail'), 'rate or quota'),
            (httpx.Response(404), 'GROQ_MODEL'),
            (httpx.Response(400), 'model or tool request'),
            (httpx.Response(200, json={'choices': []}), 'invalid response'),
            (httpx.ReadTimeout('private-upstream-detail'), 'timed out'),
        ]:
            with self.subTest(expected=expected):
                events, requests, _ = await self.run_turn([response])
                self.assertEqual(len(requests), 1)
                errors = [data['message'] for kind, data in events if kind == 'error']
                self.assertEqual(len(errors), 1)
                self.assertIn(expected, errors[0])
                self.assertNotIn('private-upstream-detail', str(events))
        with patch.object(groq, 'authentication_failed', False):
            rejected, requests, _ = await self.run_turn([httpx.Response(401)])
            next_turn, blocked_requests, _ = await self.run_turn([])
            self.assertEqual((len(requests), len(blocked_requests)), (1, 0))
            self.assertEqual(rejected, next_turn)

    async def test_limit_blocks_excess_calls_before_execution(self):
        tool = AsyncMock()
        events, requests, _ = await self.run_turn([
            reply(*(tool_call('view_cart', '{}', str(i)) for i in range(groq.MAX_TOOL_CALLS + 1))),
        ], call=tool)
        tool.assert_not_awaited()
        self.assertEqual(len(requests), 1)
        self.assertIn('tool limit', events[0][1]['message'])

    async def test_write_result_lost_stops_remaining_tools_and_provider_calls(self):
        tool = AsyncMock(side_effect=[
            {'status': 'OK', 'data': {'cart_version': 1, 'constraints': {
                'budget_source': 'profile_default', 'request_allergens': [], 'max_eta_minutes': None,
            }}},
            TimeoutError('private upstream detail'),
        ])
        events, requests, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"dal"}', 'first'),
                  tool_call('add_to_cart', '{"dish_id":"other"}', 'second')),
        ], call=tool)
        self.assertEqual([record.args[1] for record in tool.await_args_list], ['view_cart', 'add_to_cart'])
        self.assertEqual(len(requests), 1)
        self.assertIn(('tool_completed', {'label': 'Updating your cart', 'status': 'UNKNOWN'}), events)
        self.assertIn('Review the live cart', events[-1][1]['message'])
        self.assertNotIn('private upstream detail', str(events))

    async def test_repeated_tool_id_across_responses_stops_before_second_write(self):
        tool = AsyncMock(return_value={'status': 'OK', 'data': {}})
        events, requests, _ = await self.run_turn([
            reply(tool_call('view_cart', '{}', 'repeated')),
            reply(tool_call('add_to_cart', '{"dish_id":"dal"}', 'repeated')),
        ], call=tool)
        tool.assert_awaited_once_with(unittest.mock.ANY, 'view_cart', {})
        self.assertEqual(len(requests), 2)
        self.assertIn('repeated a tool call ID', events[-1][1]['message'])

    async def test_provider_rate_limit_after_confirmed_cart_write(self):
        tool = AsyncMock(side_effect=[
            {'status': 'OK', 'data': {'cart_version': 1, 'constraints': {
                'budget_source': 'profile_default', 'request_allergens': [], 'max_eta_minutes': None,
            }}},
            {'status': 'OK', 'data': {}},
        ])
        events, requests, metrics = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"dal"}', 'first')),
            httpx.Response(429),
        ], call=tool)
        self.assertEqual(len(requests), 2)
        self.assertIn('rate or quota', events[-1][1]['message'])
        self.assertIn('An earlier cart update succeeded', events[-1][1]['message'])
        self.assertEqual(metrics, {'input_tokens': 20, 'output_tokens': 5})

    async def test_provider_timeout_after_confirmed_write_does_not_repeat_mutation(self):
        tool = AsyncMock(side_effect=[
            {'status':'OK', 'data':{'cart_version':1, 'constraints':{
                'budget_source':'profile_default', 'request_allergens':[], 'max_eta_minutes':None}}},
            {'status':'OK', 'data':{}},
        ])
        session = {'history':[], 'token':'private-mcp-credential'}
        events, requests, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"dal"}', 'first')),
            httpx.ReadTimeout('private upstream detail'),
        ], session=session, call=tool)
        self.assertEqual(len(requests), 2)
        self.assertEqual([c.args[1] for c in tool.await_args_list], ['view_cart','add_to_cart'])
        self.assertIn('timed out', events[-1][1]['message'])
        self.assertIn('An earlier cart update succeeded', events[-1][1]['message'])
        self.assertNotIn('private upstream detail', str(events))
        self.assertIn('history', session)

    async def test_absolute_provider_deadline(self):
        async def stalled_request(_request):
            await asyncio.sleep(5)
            self.fail('Provider request exceeded the deadline')

        async with httpx.AsyncClient(transport=httpx.MockTransport(stalled_request)) as http:
            with patch.object(groq, 'REQUEST_DEADLINE_SECONDS', 0.01):
                with self.assertRaisesRegex(groq.GroqError, 'timed out'):
                    await groq.complete(http, 'fixture-key', 'fixture-model', [], [])

    async def test_ambiguous_followup_cart_change_never_reaches_mcp(self):
        current = {'status':'OK','data':{'cart_version':1,'constraints':{
            'budget_source':'profile_default','request_allergens':[],'max_eta_minutes':None}}}
        tool = AsyncMock(side_effect=[current,{'status':'REJECTED','message':'Cart update rejected'}])
        events,_,_ = await self.run_turn([
            reply(tool_call('add_to_cart','{"dish_id":"bad","quantity":2}','first')),
            reply(tool_call('add_to_cart','{"dish_id":"dal","quantity":2,"operation":"set"}','second')),
        ],message='Please change the cart',call=tool)
        text=''.join(data['text'] for kind,data in events if kind=='text')
        self.assertIn('review the requested cart change',text)
        completed=[data for kind,data in events if kind=='tool_completed']
        self.assertEqual([entry['status'] for entry in completed],['REJECTED','REJECTED'])
        self.assertEqual([entry['diagnostic']['mutation_sent'] for entry in completed],[True,False])
        self.assertEqual([entry.args[1] for entry in tool.await_args_list],['view_cart','add_to_cart'])

    async def test_quantity_mismatch_is_identified_before_mcp_mutation(self):
        current = {'status':'OK', 'data':{'cart_version':2, 'items':[
            {'dish_id':'d4', 'name':'Dal rice', 'quantity':1}], 'constraints':{}}}
        calls = AsyncMock(return_value=current)
        events, _, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"d4","operation":"add","quantity":2}', 'edit')),
            reply(text='Please check your cart.'),
        ], message='Make it two', call=calls)
        diagnostic = next(data['diagnostic'] for kind, data in events if kind == 'tool_completed' and data.get('tool') == 'add_to_cart')
        self.assertEqual(diagnostic, {'mutation_sent':False, 'category':'QUANTITY_ARGUMENT_MISMATCH',
                                      'operation':'add', 'dish_id':'d4', 'quantity':2})
        self.assertTrue(all(call.args[1] == 'view_cart' for call in calls.await_args_list))

    async def test_final_cart_failure_never_claims_update(self):
        current = {'status': 'OK', 'data': {'cart_version': 1, 'constraints': {
            'budget_source': 'profile_default', 'request_allergens': [], 'max_eta_minutes': None,
        }}}
        tool = AsyncMock(side_effect=[current, {'status': 'REJECTED', 'message': 'Not allowed'}])
        events, _, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"dal","quantity":2}', 'first')),
            reply(text='Your cart was updated'),
        ], message='Please change the cart', call=tool)
        text = ''.join(data['text'] for kind, data in events if kind == 'text')
        self.assertIn('could not be completed', text)
        self.assertNotIn('cart update succeeded', text)
        self.assertNotIn('Your cart was updated', text)

    async def test_retry_after_is_bounded_and_does_not_retry(self):
        for header, delay, expected in [
            ('45', 45, 'waiting 45 seconds'),
            ('untrusted private detail', None, 'Wait and review'),
            ('999999999999999999999', None, 'Wait and review'),
        ]:
            events, requests, _ = await self.run_turn([
                httpx.Response(429, headers={'Retry-After': header})
            ])
            self.assertEqual(len(requests), 1)
            self.assertEqual([data for kind, data in events if kind == 'provider_limitation'], [
                {'provider': 'groq', 'reason': 'rate_limit_or_quota', 'retry_after_seconds': delay},
            ])
            errors = [data['message'] for kind, data in events if kind == 'error']
            self.assertEqual(len(errors), 1)
            self.assertIn(expected, errors[0])
            if delay is None:
                self.assertNotIn(header, str(events))

    async def test_model_ambiguous_edit_stops_and_keeps_clarification(self):
        cart = {'status':'OK', 'data':{'cart_version':4, 'items':[
            {'dish_id':'d1','name':'Paneer bowl','quantity':1},
            {'dish_id':'d4','name':'Dal rice','quantity':1},
        ]}}
        session = {'history':[], 'token':'private-mcp-credential'}
        calls = AsyncMock(return_value=cart)
        events, requests, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"d4","operation":"set","quantity":2}', 'edit')),
        ], message='Make it two', session=session, call=calls)
        self.assertEqual(len(requests), 1)
        self.assertEqual([record.args[1] for record in calls.await_args_list], ['view_cart', 'view_cart'])
        self.assertEqual(session['pending_quantity']['cart_version'], 4)
        self.assertIn('Which cart item should I change?', str(events))
        self.assertEqual(session['history'][-1]['content'], 'Which cart item should I change?')

    async def test_food_for_two_asks_portions_without_cart_write(self):
        session = {'history':[], 'token':'private-mcp-credential'}
        calls = AsyncMock()
        events, requests, _ = await self.run_turn([
            reply(tool_call('add_to_cart', '{"dish_id":"d4","quantity":2}', 'edit')),
        ], message='Order food for two', session=session, call=calls)
        self.assertEqual(len(requests), 1)
        calls.assert_not_awaited()
        self.assertIn('How many portions', str(events))
        self.assertNotIn('pending_quantity', session)
