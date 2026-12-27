"""Controlled SSE tests; these do not call a live provider."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from backend import genie, groq


def frame(delta, finish=None):
    return ('data: '+json.dumps({'choices':[{'index':0,'delta':delta,'finish_reason':finish}]})+'\n\n').encode()

class Pieces(httpx.AsyncByteStream):
    def __init__(self, pieces, release=None):
        self.pieces=pieces;self.release=release;self.closed=False
    async def __aiter__(self):
        for index,piece in enumerate(self.pieces):
            if index==1 and self.release is not None:await self.release.wait()
            yield piece
    async def aclose(self):self.closed=True

class ProviderStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_actual_text_arrives_before_provider_finishes(self):
        release=asyncio.Event();stream=Pieces([
            frame({'content':'Please consider these independently described choices. '*5}),
            frame({'content':'You can ask for further details.'},'stop'),b'data: [DONE]\n\n'],release)
        requests=[]
        def handler(request):
            requests.append(json.loads(request.content));return httpx.Response(200,stream=stream)
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        session={'history':[],'token':'fixture'}
        with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-model','TWIGGY_GROQ_STREAMING':'1'}), \
             patch.object(genie.httpx,'AsyncClient',return_value=client):
            turn=genie.groq_turn('Compare two styles of savory snacks',session,mcp)
            first=await asyncio.wait_for(anext(turn),3)
            self.assertEqual(first[0],'provider_draft');self.assertFalse(release.is_set())
            release.set();events=[item async for item in turn]
        self.assertTrue(requests[0]['stream'])
        self.assertIn('provider_draft_clear',[kind for kind,_ in events])
        self.assertIn('further details',''.join(data.get('text','') for kind,data in events if kind=='text'))
        self.assertTrue(stream.closed)

    async def test_fragmented_tool_arguments_are_assembled_before_return(self):
        pieces=[frame({'tool_calls':[{'index':0,'id':'call-a','type':'function','function':{'name':'view_','arguments':'{\"a\":'}}]}),
                frame({'tool_calls':[{'index':0,'function':{'name':'cart','arguments':'1}'}}]},'tool_calls'),b'data: [DONE]\n\n']
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=Pieces(pieces)))) as client:
            assistant,_=await groq.complete_stream(client,'fixture','fixture',[],[],AsyncMock())
        fn=assistant['tool_calls'][0]['function']
        self.assertEqual((fn['name'],json.loads(fn['arguments'])),('view_cart',{'a':1}))

    async def test_multiline_sse_and_split_crlf_keep_terminal_usage(self):
        chunks = [
            b': ping\r', b'\n\r\nevent: message\r\ndata: {"choices": [\r\n',
            b'data: {"delta": {"content": "Hello"}, "finish_reason": "stop"}]}\r\n\r\n',
            b'data: {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 3}}\r\n\r\n',
            b'data: [DONE]\r\n\r\n',
        ]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=Pieces(chunks)))) as client:
            assistant,usage=await groq.complete_stream(client,'fixture','fixture',[],[],AsyncMock())
        self.assertEqual(assistant['content'],'Hello')
        self.assertEqual(usage,{'prompt_tokens':12,'completion_tokens':3})

    async def test_partial_done_marker_and_post_finish_data_do_not_authorize_tools(self):
        first=frame({'tool_calls':[{'index':0,'id':'one','type':'function',
                                  'function':{'name':'view_cart','arguments':'{}'}}]},'tool_calls')
        for tail in (b'data: [DONE]\n', frame({'content':'late'})+b'data: [DONE]\n\n'):
            with self.subTest(tail=tail):
                transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=Pieces([first,tail])))
                async with httpx.AsyncClient(transport=transport) as client:
                    with self.assertRaises(groq.GroqError) as error:
                        await groq.complete_stream(client,'fixture','fixture',[],[],AsyncMock())
                self.assertIsNone(error.exception.reported_usage)

    async def test_interrupted_tool_arguments_never_return_a_call(self):
        pieces=[frame({'tool_calls':[{'index':0,'id':'call-a','type':'function','function':{'name':'add_to_cart','arguments':'{\"dish_id\":'}}]})]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=Pieces(pieces)))) as client:
            with self.assertRaises(groq.GroqError):await groq.complete_stream(client,'fixture','fixture',[],[],AsyncMock())

    async def test_stopping_after_draft_cancels_upstream(self):
        release=asyncio.Event();stream=Pieces([frame({'content':'A tentative suggestion with useful context. '*8}),frame({},'stop'),b'data: [DONE]\n\n'],release)
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=stream)))
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-model','TWIGGY_GROQ_STREAMING':'1'}),patch.object(genie.httpx,'AsyncClient',return_value=client):
            turn=genie.groq_turn('Compare two styles of savory snacks',{'history':[],'token':'fixture'},mcp)
            self.assertEqual((await asyncio.wait_for(anext(turn),3))[0],'provider_draft')
            await turn.aclose()
        self.assertTrue(stream.closed)

    async def test_tool_after_visible_draft_is_not_dispatched(self):
        pieces=[frame({'content':'These are tentative considerations for your request. '*6}),
                frame({'tool_calls':[{'index':0,'id':'call-a','type':'function','function':{'name':'add_to_cart','arguments':'{"dish_id":"x"}'}}]},'tool_calls'),b'data: [DONE]\n\n']
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=Pieces(pieces))))
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(name='add_to_cart',description='',inputSchema={'type':'object'})])))
        calls=AsyncMock()
        with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-model','TWIGGY_GROQ_STREAMING':'1'}),patch.object(genie.httpx,'AsyncClient',return_value=client),patch.object(genie,'call',calls):
            events=[event async for event in genie.groq_turn('Compare two styles of savory snacks',{'history':[],'token':'fixture'},mcp)]
        self.assertIn('provider_draft',[kind for kind,_ in events]);self.assertIn('error',[kind for kind,_ in events])
        calls.assert_not_awaited()

    async def test_incomplete_stream_clears_draft_and_reports_error(self):
        stream=Pieces([frame({'content':'These are tentative considerations for your request. '*6})])
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=stream)))
        mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
        with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-model','TWIGGY_GROQ_STREAMING':'1'}),patch.object(genie.httpx,'AsyncClient',return_value=client):
            events=[event async for event in genie.groq_turn('Compare two styles of savory snacks',{'history':[],'token':'fixture'},mcp)]
        kinds=[kind for kind,_ in events]
        self.assertLess(kinds.index('provider_draft'),kinds.index('provider_draft_clear'))
        self.assertIn('error',kinds)

    async def test_budgeted_interrupted_stream_records_unknown_and_starts_no_tool(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from backend import workflow_context
        with tempfile.TemporaryDirectory() as folder:
            database=str(Path(folder)/'attempts.sqlite3')
            migration=Path(__file__).resolve().parents[1]/'migrations'/'015_workflow_leases.sql'
            with sqlite3.connect(database) as db:db.executescript(migration.read_text())
            execution=workflow_context.Workflow.start(1,observed_token_limit=10000,estimated_token_limit=20000)
            execution.journal_path=database;execution.journal_session='fixture-session'
            stream=Pieces([frame({'content':'These are tentative considerations for your request. '*6})])
            client=httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,stream=stream)))
            mcp=SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])))
            calls=AsyncMock(); marker=workflow_context.CURRENT.set(execution)
            try:
                with patch.dict('os.environ',{'GROQ_API_KEY':'fixture','GROQ_MODEL':'fixture-model','TWIGGY_GROQ_STREAMING':'1'}),patch.object(genie.httpx,'AsyncClient',return_value=client),patch.object(genie,'call',calls):
                    events=[event async for event in genie.groq_turn('Compare two styles of savory snacks',{'history':[],'token':'fixture'},mcp)]
            finally:workflow_context.CURRENT.reset(marker)
            kinds=[kind for kind,_ in events]
            self.assertIn('provider_draft',kinds);self.assertIn('provider_draft_clear',kinds);self.assertIn('error',kinds)
            calls.assert_not_awaited()
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute('SELECT state FROM provider_attempts_v1').fetchall(),[('USAGE_UNKNOWN',)])

if __name__=='__main__':unittest.main()

class ProviderStreamHTTPTest(unittest.TestCase):
    def test_customer_receives_provider_draft_before_controlled_provider_finishes(self):
        import os
        from pathlib import Path
        import socket
        import sqlite3
        import subprocess
        import sys
        import tempfile
        import time
        root=Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            tmp=Path(folder); release=tmp/'release'; database=tmp/'app.sqlite3'
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'; bootstrap=tmp/'server.py'
            bootstrap.write_text(r'''import asyncio,json,os,uvicorn
from pathlib import Path
from fastapi.responses import StreamingResponse
from backend.app import app
from backend import chat_sse,groq

chat_sse.HEARTBEAT_SECONDS=.05
groq.COMPLETIONS_URL=os.environ['TEST_BASE']+'/test/provider'

@app.post('/test/provider')
async def provider():
    async def chunks():
        def frame(delta, finish_reason=None):
            return 'data: '+json.dumps({'choices':[{'index':0,'delta':delta,'finish_reason':finish_reason}]})+'\n\n'
        yield frame({'content':'Here is a tentative idea for your consideration. '*6})
        release=Path(os.environ['TEST_RELEASE'])
        for _ in range(200):
            if release.exists():break
            await asyncio.sleep(.05)
        mode=release.read_text() if release.exists() else ''
        if mode in ('tool','malformed'):
            command={'index':0,'id':'late-call','type':'function',
                     'function':{'name':'add_to_cart','arguments':'{' if mode=='malformed' else '{"dish_id":"d4"}'}}
            yield frame({'tool_calls':[command]},'tool_calls')
        else:
            yield frame({'content':'Please tell me more.'},'stop')
        if mode!='missing':
            usage={'choices':[],'usage':{'prompt_tokens':100,'completion_tokens':10000 if mode=='exhausted' else 85}}
            yield 'data: '+json.dumps(usage)+'\n\n'
        yield 'data: [DONE]\n\n'
    return StreamingResponse(chunks(),media_type='text/event-stream')

app.router.routes.insert(0,app.router.routes.pop())
uvicorn.run(app,host='127.0.0.1',port=%d,ws='none',access_log=False)
'''%port)
            env={**os.environ,'TWIGGY_DEV_DB':str(database),'TWIGGY_MCP_URL':base+'/mcp',
                 'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-only',
                 'TWIGGY_GROQ_STREAMING':'1','TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT':'20000',
                 'TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT':'10000','NO_PROXY':'127.0.0.1,localhost','TEST_BASE':base,'TEST_RELEASE':str(release)}
            env['PYTHONPATH']=str(root)+os.pathsep+env.get('PYTHONPATH','')
            process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=15) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('App exited')
                        try:
                            if client.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('App not ready')
                    self.assertEqual(client.post('/api/genie/session',json={'city':'Pune','diet':'veg','allergens':[],'budget':500}).status_code,200)
                    for mode,state,total in (('normal','REPORTED',85),('exhausted','REPORTED',10000),
                                             ('tool','REPORTED',85),('malformed','REPORTED',85),
                                             ('missing','USAGE_UNKNOWN',None)):
                        with self.subTest(mode=mode):
                            release.unlink(missing_ok=True)
                            events=[];heartbeats=0
                            with client.stream('POST','/api/genie/chat',json={'message':'Hello there'}) as response:
                                response.raise_for_status()
                                for line in response.iter_lines():
                                    if line.startswith('event: '):events.append(line[7:])
                                    if line==': keep-alive' and 'provider_draft' in events:
                                        heartbeats+=1
                                        if heartbeats==2:release.write_text(mode)
                            self.assertGreaterEqual(heartbeats,2,events)
                            self.assertLess(events.index('provider_draft'),events.index('provider_draft_clear'))
                            self.assertIn('done',events)
                            self.assertEqual('text' in events,mode=='normal',events)
                            self.assertEqual('error' in events,mode!='normal',events)
                            with sqlite3.connect(database) as db:
                                attempt=db.execute(
                                    'SELECT state,reported_input,reported_output FROM provider_attempts_v1 ORDER BY rowid DESC LIMIT 1'
                                ).fetchone()
                                self.assertEqual(attempt,(state,100 if total is not None else None,total))
                                self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                                self.assertEqual(db.execute("SELECT count(*) FROM provider_tool_admissions_v1 WHERE tool='add_to_cart'").fetchone()[0],0)
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()
