import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx
from backend import diagnostics, genie, groq
from tools.organizer_diagnostic_server import bind_organizer_sessions
from evals import organizer_tasks


class OrganizerPrivateDiagnosticsTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_diagnostics_count_filtered_facts_without_identifiers(self):
        records = []
        class Collector:
            def append(self, record): records.append(record)
        constraints = {'diet':'veg','profile_allergens':[],'request_allergens':[],
                       'budget_paise':10000,'per_item_budget_paise':None,
                       'min_spice_level':None,'max_spice_level':None,'max_eta_minutes':None}
        candidate = {'id':'private-dish','kind':'veg','allergens':[],
                     'jain_friendly':False,'price_paise':20000}
        async def call(_session, name, _args):
            if name == 'search_restaurants':
                return {'status':'OK','data':{'restaurants':[{'id':'private-restaurant','matching_dishes':[candidate]}]}}
            return {'status':'OK','data':{'constraints':constraints,'items':[],'total_paise':0,'cart_version':0}}
        token = diagnostics.COLLECTOR.set(Collector())
        try:
            with patch.object(genie, 'call', side_effect=call):
                result = await genie.execute_tool(None, 'search_restaurants', {})
        finally:
            diagnostics.COLLECTOR.reset(token)
        self.assertEqual(result['data']['restaurants'], [])
        event = next(r for r in records if r['event'] == 'post_mcp_candidate_filter')
        self.assertEqual(event['scope'], 'mcp_returned_candidates_only')
        self.assertEqual(event['counts']['budget'], 1)
        self.assertEqual(event['counts']['rejected'], 1)
        self.assertNotIn('private-dish', json.dumps(records))
        self.assertNotIn('private-restaurant', json.dumps(records))

    async def test_transport_records_actual_tool_without_request_or_result_text(self):
        records = []
        class Collector:
            def append(self, record): records.append(record)
        class Result:
            isError = False
            structuredContent = {'status':'OK', 'private':'gsk-do-not-record'}
        class Session:
            async def call_tool(self, name, args): return Result()
        token = diagnostics.COLLECTOR.set(Collector())
        try:
            result = await genie.call(Session(), 'view_cart', {'private':'gsk-do-not-record'})
        finally:
            diagnostics.COLLECTOR.reset(token)
        self.assertEqual(result['status'], 'OK')
        self.assertEqual([r['event'] for r in records], ['mcp_transport_start', 'mcp_transport_result'])
        self.assertTrue(all(r['tool'] == 'view_cart' for r in records))
        self.assertNotIn('gsk-do-not-record', json.dumps(records))

    async def test_bound_intent_failure_is_classified_and_private_without_retry(self):
        for status, code, category in [(400, 'tool_use_failed', 'tool_call_generation_failure'),
                                        (418, 'secret-code', 'unknown_provider_failure')]:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as td:
                root = Path(td); dbpath = root / 'db'
                with sqlite3.connect(dbpath) as db:
                    db.execute('create table users(id integer primary key)')
                    db.execute('insert into users values(1)')
                journal = diagnostics.PrivateJournal(root / 'provider.jsonl')
                calls = []
                def upstream(request):
                    calls.append(request)
                    return httpx.Response(status, json={'error': {'code': code, 'message': 'Bearer gsk-secret Hidden Road'}}, headers={'retry-after': '17'})
                async def app(scope, receive, send):
                    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                        try: await groq.complete(client, 'gsk-secret', 'openai/gpt-oss-120b', [], [])
                        except groq.GroqError as error:
                            diagnostics.emit({'event': 'provider_failure', 'provider': 'groq', 'classification': error.classification,
                                              'http_status': error.http_status, 'code': error.code, 'retry_after_seconds': error.retry_after_seconds,
                                              'configured_model': diagnostics.model_id('openai/gpt-oss-120b')})
                    await send({'type':'http.response.start','status':200,'headers':[]})
                    await send({'type':'http.response.body','body':b'ok'})
                wrapped = bind_organizer_sessions(app, dbpath, journal, 'a'*32, {'private': {'uid':1}}, [{'id':2,'text':'request'}])
                try:
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped), base_url='http://test') as client:
                        await client.post('/api/genie/chat', json={'message':'request'}, headers={'Cookie':'twiggy_session=private'})
                    self.assertIsNone(diagnostics.COLLECTOR.get())
                finally: journal.close()
                text = (root/'provider.jsonl').read_text(); row = json.loads(text)
                self.assertEqual((row['intent_id'], row['classification'], row['http_status']), (2, category, status))
                self.assertEqual(row['retry_after_seconds'], 17)
                self.assertEqual(row['code'], code if status == 400 else None)
                self.assertEqual(len(calls), 1)
                for secret in ('gsk-secret', 'Hidden Road', 'secret-code', 'private'):
                    self.assertNotIn(secret, text)

    async def test_default_collector_is_disabled(self):
        self.assertIsNone(diagnostics.COLLECTOR.get())
        diagnostics.emit({'event':'ignored'})
        self.assertIsNone(diagnostics.COLLECTOR.get())


class OrganizerStopTest(unittest.TestCase):
    def test_observation_reports_scope_and_omits_private_text(self):
        case = {'profile':{'diet':'veg','allergens':['secret-allergen'],'budget':500}}
        events = {'meal_basket_review':[{}]}
        observation = {'recommendations':[{'id':'item'}], 'items':[],
                       'response_text':'secret response?', 'order_id':None, 'approval':None}
        result = organizer_tasks.safe_observation(case, events, observation,
                                                  {'item':{'veg_type':'veg','allergens':None,'price':100}})
        self.assertEqual(result['returned_candidates'], 1)
        self.assertEqual(result['source_coverage']['allergens_unknown'], 1)
        self.assertEqual(result['rejection_categories'], 'unavailable_from_public_events')
        self.assertEqual(result['review_events'], ['meal_basket_review'])
        self.assertTrue(result['question_present'])
        self.assertNotIn('secret', json.dumps(result))

    def test_explicit_pacing_between_cases_only(self):
        cases = [{'id':i, 'text':'request', 'profile':{'diet':'veg','allergens':[],'city':'Pune'}, 'expect':{}} for i in (1,2,3)]
        with tempfile.TemporaryDirectory() as td:
            args=['organizer_tasks','archive.zip','--url','http://127.0.0.1:8001','--allow-loopback-http',
                  '--provider','groq','--output',str(Path(td)/'result.json'),'--inter-case-seconds','11']
            outcomes=[{'status':'indeterminate','intent_id':1,'execution_attempted':True,'constraint_violation':None},
                      {'status':'provider_failure','intent_id':2,'execution_attempted':True,'constraint_violation':None}]
            with patch('sys.argv',args), patch.object(organizer_tasks,'load_cases',return_value=cases), \
                 patch.object(organizer_tasks,'read_archive',return_value={'dishes.json':[]}), \
                 patch.object(organizer_tasks,'run_case',side_effect=outcomes) as run, \
                 patch.object(organizer_tasks.time,'sleep') as sleep, patch('builtins.print'):
                organizer_tasks.main()
            self.assertEqual(run.call_count,2)
            sleep.assert_called_once_with(11)

    def test_provider_failure_stops_without_retry(self):
        cases = [{'id': i, 'text': 'request', 'profile': {'diet':'veg', 'allergens':[], 'city':'Pune'}, 'expect':{}} for i in (1, 2)]
        with tempfile.TemporaryDirectory() as td:
            args = ['organizer_tasks', 'archive.zip', '--url', 'http://127.0.0.1:8001', '--allow-loopback-http',
                    '--provider', 'groq', '--output', str(Path(td)/'result.json')]
            failed = {'status':'provider_failure', 'reasons':['provider_error'], 'intent_id':1,
                      'execution_attempted':True, 'constraint_violation':None}
            with patch('sys.argv', args), patch.object(organizer_tasks, 'load_cases', return_value=cases), \
                    patch.object(organizer_tasks, 'read_archive', return_value={'dishes.json':[]}), \
                    patch.object(organizer_tasks, 'run_case', return_value=failed) as run, \
                    patch('builtins.print'):
                organizer_tasks.main()
            result = json.loads((Path(td)/'result.json').read_text())
            self.assertEqual(run.call_count, 1)
            self.assertEqual([c['status'] for c in result['cases']], ['provider_failure', 'blocked'])
            self.assertFalse(result['cases'][1]['execution_attempted'])

    def test_interruption_preserves_dispatch_and_unattempted_evidence(self):
        cases = [{'id':i, 'text':'request', 'profile':{'diet':'veg','allergens':[],'city':'Pune'}, 'expect':{}} for i in (1,2)]
        with tempfile.TemporaryDirectory() as td:
            output=Path(td)/'result.json'
            args=['organizer_tasks','archive.zip','--url','http://127.0.0.1:8001','--allow-loopback-http',
                  '--provider','groq','--output',str(output)]
            def interrupted(*unused):
                snapshot=json.loads(output.read_text())
                self.assertEqual([row['status'] for row in snapshot['cases']], ['in_progress','not_attempted'])
                self.assertTrue(snapshot['cases'][0]['execution_attempted'])
                self.assertFalse(snapshot['cases'][1]['execution_attempted'])
                raise KeyboardInterrupt()
            with patch('sys.argv',args), patch.object(organizer_tasks,'load_cases',return_value=cases), \
                 patch.object(organizer_tasks,'read_archive',return_value={'dishes.json':[]}), \
                 patch.object(organizer_tasks,'run_case',side_effect=interrupted):
                with self.assertRaises(KeyboardInterrupt): organizer_tasks.main()
            snapshot=json.loads(output.read_text())
            self.assertEqual(snapshot['attempted'],1)
            self.assertEqual(snapshot['outcomes']['in_progress'],1)
            self.assertEqual(snapshot['outcomes']['not_attempted'],1)
            self.assertEqual(output.stat().st_mode & 0o777,0o600)

    def test_evaluator_output_requires_private_directory_outside_project(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            project = root / 'project'; project.mkdir()
            private = root / 'private'; private.mkdir(mode=0o700)
            self.assertEqual(organizer_tasks.validate_private_destination(private / 'result.json', project), private)
            with self.assertRaises(ValueError):
                organizer_tasks.validate_private_destination(project / 'result.json', project)
            private.chmod(0o755)
            with self.assertRaises(ValueError):
                organizer_tasks.validate_private_destination(private / 'result.json', project)
            with self.assertRaises(ValueError):
                organizer_tasks.validate_private_destination(root / 'missing' / 'result.json', project)

    def test_provider_failure_observes_unchanged_cart_and_order(self):
        cart = {'cart_version':0, 'items':[], 'total_paise':0, 'constraints':{}}
        def handler(request):
            if request.url.path == '/api/catalog/source': return httpx.Response(200, json={'source':'organizer-v1'})
            if request.url.path == '/api/genie/session': return httpx.Response(200, json={'provider':'groq', 'cart':cart})
            if request.url.path == '/api/genie/chat': return httpx.Response(200, text='event: error\ndata: {"message":"Groq error"}\n\n')
            return httpx.Response(200, json={'cart':cart, 'order_id':None})
        real_client = httpx.Client
        def client(**kwargs): return real_client(transport=httpx.MockTransport(handler), **kwargs)
        case = {'id':2,'text':'request','profile':{'diet':'jain','allergens':[],'city':'Mumbai'},'expect':{}}
        detail = {}
        with patch.object(organizer_tasks.httpx, 'Client', side_effect=client):
            result = organizer_tasks.run_case('http://test', case, {}, 'groq', 500, detail)
        self.assertEqual(result['status'], 'provider_failure')
        self.assertEqual(detail['before'], detail['after'])
        self.assertFalse(detail['order_present_after'])
