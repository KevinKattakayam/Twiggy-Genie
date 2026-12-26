"""OpenAI Responses adapter for explicitly configured pre-tool Groq fallback.

Never selected implicitly. Only protocol normalization is performed here; tool
execution and customer authorization remain with Genie.
"""
import asyncio
import httpx
from backend import groq, provider_resilience

URL='https://api.openai.com/v1/responses'


def normalize_messages(messages):
    result=[]
    for message in messages:
        role=message.get('role')
        if role=='tool':
            result.append({'type':'function_call_output','call_id':message['tool_call_id'],'output':message['content']})
        elif role=='assistant' and message.get('tool_calls'):
            if message.get('content'):result.append({'role':'assistant','content':message['content']})
            for call in message['tool_calls']:
                result.append({'type':'function_call','call_id':call['id'],'name':call['function']['name'],
                               'arguments':call['function']['arguments']})
        elif role in ('system','user','assistant'):
            result.append({'role':role,'content':message.get('content') or ''})
        else:raise ValueError('Unsupported provider message')
    return result


async def complete(http,key,model,messages,tools):
    try:
        circuit=provider_resilience.circuit_for('openai',model); lease=circuit.acquire()
    except provider_resilience.CircuitOpen:
        raise groq.GroqError('The fallback provider is temporarily unavailable.',classification='circuit_open') from None
    try:
        specs=[{'type':'function','name':x['function']['name'],'description':x['function'].get('description',''),
                'parameters':x['function']['parameters'],'strict':False} for x in tools]
        from backend import workflow_context
        execution=workflow_context.CURRENT.get()
        output_limit=execution.provider_output_limit(1000) if execution is not None else 1000
        try:
            response=await http.post(URL,headers={'Authorization':'Bearer '+key},json={'model':model,
                'input':normalize_messages(messages),'tools':specs,'store':False,'max_output_tokens':output_limit})
        except (httpx.TimeoutException,TimeoutError):
            raise groq.GroqError('The fallback provider timed out.',classification='timeout') from None
        except httpx.RequestError:
            raise groq.GroqError('The fallback provider is unavailable.',classification='connection_failure') from None
        if response.status_code!=200:
            classification,code,retry=groq.provider_error_details(response)
            raise groq.GroqError('The fallback provider could not complete the request.',classification=classification,
                                 http_status=response.status_code,code=code,retry_after_seconds=retry)
        try:
            payload=response.json(); outputs=payload['output']
            if payload.get('status')!='completed' or not isinstance(outputs,list):raise ValueError()
            calls=[];texts=[];ids=set()
            for item in outputs:
                if not isinstance(item,dict):raise ValueError()
                if item.get('type')=='function_call':
                    ident=item['call_id'];name=item['name'];args=item['arguments']
                    if not all(isinstance(x,str) and x for x in (ident,name,args)) or ident in ids:raise ValueError()
                    ids.add(ident);calls.append({'id':ident,'type':'function','function':{'name':name,'arguments':args}})
                elif item.get('type')=='message':
                    for part in item.get('content',[]):
                        if part.get('type')=='output_text':
                            if not isinstance(part.get('text'),str):raise ValueError()
                            texts.append(part['text'])
            assistant={'role':'assistant','content':'\n'.join(texts) or None}
            if calls:assistant['tool_calls']=calls
            usage=payload.get('usage') or {}
            if not isinstance(usage,dict):raise ValueError()
            normalized={'prompt_tokens':usage.get('input_tokens'),'completion_tokens':usage.get('output_tokens')}
        except (ValueError,KeyError,TypeError,AttributeError):
            raise groq.GroqError('The fallback provider returned an invalid response.',classification='malformed_response') from None
    except groq.GroqError as error:
        circuit.failure(lease,error.classification,error.retry_after_seconds);raise
    except BaseException:
        circuit.abandon(lease);raise
    circuit.success(lease)
    return assistant,normalized
