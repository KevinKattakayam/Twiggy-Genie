"""Acceptance-only deterministic transports; not used by production entrypoint."""
import os
from pathlib import Path
from backend import groq,provider_openai_normalized
from backend.app import app

_trace=Path(os.environ['TWIGGY_TEST_PROVIDER_TRACE'])
_calls=0

def record(name):
    with _trace.open('a',encoding='ascii') as stream:stream.write(name+'\n')

async def primary(*args,**kwargs):
    global _calls
    _calls+=1;record('groq')
    if os.environ.get('TWIGGY_TEST_POST_COMMIT')=='1' and _calls==1:
        return {'role':'assistant','content':None,'tool_calls':[{'id':'synthetic-write','type':'function',
            'function':{'name':'add_to_cart','arguments':'{"dish_id":"economy","quantity":1,"operation":"add"}'}}]},{}
    if os.environ.get('TWIGGY_TEST_POST_READ')=='1' and _calls==1:
        return {'role':'assistant','content':None,'tool_calls':[{'id':'synthetic-read','type':'function',
            'function':{'name':'view_cart','arguments':'{}'}}]},{}
    raise groq.GroqError('Synthetic rate limit.',classification='rate_limit',retry_after_seconds=1)

async def secondary(*args,**kwargs):
    record('openai')
    if os.environ.get('TWIGGY_TEST_POST_COMMIT')=='1':
        messages=args[3]
        assert any(m.get('role')=='tool' and m.get('tool_call_id')=='synthetic-write' and
                   'COMMITTED' in m.get('content','') for m in messages)
        record('committed-result-preserved')
        return {'role':'assistant','content':None,'tool_calls':[{'id':'synthetic-duplicate','type':'function',
            'function':{'name':'add_to_cart','arguments':'{"dish_id":"economy","quantity":1,"operation":"add"}'}}]},{}
    if os.environ.get('TWIGGY_TEST_POST_READ')=='1':
        messages=args[3]
        assert any(m.get('role')=='tool' and m.get('tool_call_id')=='synthetic-read' and
                   'cart_version' in m.get('content','') for m in messages)
        record('authoritative-read-result-preserved')
    return {'role':'assistant','content':'Synthetic fallback response.'},{'prompt_tokens':1,'completion_tokens':1}

if os.environ.get('TWIGGY_TEST_ATTEMPT_LIMIT')=='1':
    from backend import workflow_context
    original_start=workflow_context.Workflow.start
    def limited_start(owner_id):return original_start(owner_id,attempts=1)
    workflow_context.Workflow.start=limited_start

groq.complete=primary
provider_openai_normalized.complete=secondary
