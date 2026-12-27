"""Groq Chat Completions transport for application-executed tools."""
import asyncio
import codecs
import json

import httpx
from backend import diagnostics

COMPLETIONS_URL = "https://api.groq.com/openai/v1/chat/completions"
MAX_TOOL_CALLS = 4
REQUEST_DEADLINE_SECONDS = 20
MAX_COMPLETION_TOKENS = 1024
# Server configuration is loaded at startup. Restart after correcting a rejected key.
authentication_failed = False


class GroqError(Exception):
    """Carries a fixed, user-safe message, never an upstream response body."""
    def __init__(self,message,*,classification='unknown_provider_failure',http_status=None,code=None,retry_after_seconds=None,reported_usage=None):
        super().__init__(message)
        self.classification=classification;self.http_status=http_status;self.code=code;self.retry_after_seconds=retry_after_seconds
        self.reported_usage=reported_usage


async def _bounded_stream_lines(response):
    if response.headers.get('content-encoding','identity').casefold() not in ('','identity'):
        raise ValueError('Unsupported content encoding')
    decoder=codecs.getincrementaldecoder('utf-8')('strict');buffer=''
    async for chunk in response.aiter_raw():
        if len(chunk)>262144:raise ValueError('Stream frame too large')
        buffer+=decoder.decode(chunk)
        while '\n' in buffer:
            line,buffer=buffer.split('\n',1)
            if len(line)>262144:raise ValueError('Stream frame too large')
            yield line.rstrip('\r')
        if len(buffer)>262144:raise ValueError('Stream frame too large')
    buffer+=decoder.decode(b'',final=True)
    if buffer:raise ValueError('Unterminated stream line')


async def _bounded_stream_frames(response):
    """Decode complete SSE frames, including multiline data and comments."""
    data = []
    frame_size = 0
    async for line in _bounded_stream_lines(response):
        if not line:
            if data:
                yield '\n'.join(data)
            data.clear()
            frame_size = 0
        elif line.startswith('data:'):
            value = line[5:].removeprefix(' ')
            frame_size += len(value) + 1
            if frame_size > 262144:
                raise ValueError('Stream frame too large')
            data.append(value)
        elif not line.startswith((':', 'event:', 'id:', 'retry:')):
            raise ValueError('Invalid stream field')
    if data:
        raise ValueError('Unterminated stream frame')


async def complete_stream(http, key, model, messages, tools, on_text):
    """Consume actual provider SSE; tool calls are returned only when complete.

    The callback receives untrusted provisional text. The caller decides
    whether any text may be shown and never executes a partial tool call.
    """
    global authentication_failed
    if authentication_failed:
        raise GroqError('Groq rejected the configured credential. Check GROQ_API_KEY and restart Genie.',classification='authentication_failure')
    from backend import workflow_context
    execution=workflow_context.CURRENT.get()
    output_limit=execution.provider_output_limit(MAX_COMPLETION_TOKENS) if execution is not None else MAX_COMPLETION_TOKENS
    text_parts=[]; calls={}; usage={}; reason=None; done=False; size=0; frame_bytes=0; frame_count=0
    stage='transport'
    try:
        async with asyncio.timeout(REQUEST_DEADLINE_SECONDS):
            async with http.stream('POST',COMPLETIONS_URL,headers={'Authorization':'Bearer '+key,'Accept-Encoding':'identity'},json={
                'model':model,'messages':messages,'tools':tools,'tool_choice':'auto',
                'parallel_tool_calls':False,'max_completion_tokens':output_limit,
                'stream':True,'stream_options':{'include_usage':True}}) as response:
                if response.status_code!=200:
                    # Classify by status and headers only: never buffer an
                    # unbounded or sensitive upstream error body.
                    safe=httpx.Response(response.status_code,headers=response.headers,content=b'')
                    category,code,retry=provider_error_details(safe)
                    if response.status_code==401:authentication_failed=True
                    raise GroqError('Groq could not complete the request. Check the cart before retrying.',
                                    classification=category,http_status=response.status_code,code=code,retry_after_seconds=retry)
                stage='framing'
                async for raw in _bounded_stream_frames(response):
                    raw=raw.strip()
                    if raw=='[DONE]':done=True;break
                    size+=len(raw);frame_bytes+=len(raw.encode('utf-8'));frame_count+=1
                    stage='frame_size'
                    if size>262144:raise ValueError('Stream too large')
                    stage='frame_json'
                    payload=json.loads(raw)
                    if not isinstance(payload,dict):raise ValueError('Invalid payload')
                    if isinstance(payload.get('usage'),dict):usage=payload['usage']
                    if isinstance(payload.get('x_groq'),dict) and isinstance(payload['x_groq'].get('usage'),dict):usage=payload['x_groq']['usage']
                    stage='choice'
                    choices=payload.get('choices',[])
                    if not isinstance(choices,list) or len(choices)>1:raise ValueError('Invalid choices')
                    if not choices:
                        stage='framing'
                        continue
                    choice=choices[0]
                    if not isinstance(choice,dict) or choice.get('index',0)!=0:raise ValueError('Invalid choice')
                    delta=choice.get('delta')
                    if delta is None:delta={}
                    if not isinstance(delta,dict) or delta.get('role','assistant') not in (None,'assistant'):raise ValueError('Invalid delta')
                    if reason is not None and (delta or choice.get('finish_reason') is not None):
                        raise ValueError('Choice continued after finish')
                    fragment=delta.get('content')
                    if fragment is not None:
                        if not isinstance(fragment,str):raise ValueError('Invalid text')
                        text_parts.append(fragment)
                        await on_text(fragment)
                    stage='tool_fragments'
                    fragments=delta.get('tool_calls')
                    if fragments is None:fragments=[]
                    if not isinstance(fragments,list):raise ValueError('Invalid tool calls')
                    for part in fragments:
                        if not isinstance(part,dict) or type(part.get('index')) is not int or not 0<=part['index']<MAX_TOOL_CALLS:raise ValueError('Invalid tool index')
                        item=calls.setdefault(part['index'],{'id':'','type':None,'name':'','arguments':''})
                        if part.get('id') is not None:
                            if not isinstance(part['id'],str):raise ValueError('Invalid tool ID')
                            item['id']+=part['id']
                        if part.get('type') is not None:
                            if part['type']!='function' or item['type'] not in (None,'function'):raise ValueError('Invalid tool type')
                            item['type']='function'
                        fn=part.get('function')
                        if fn is None:fn={}
                        if not isinstance(fn,dict):raise ValueError('Invalid function')
                        for field in ('name','arguments'):
                            if fn.get(field) is not None:
                                if not isinstance(fn[field],str):raise ValueError('Invalid function fragment')
                                item[field]+=fn[field]
                    stage='finish'
                    if choice.get('finish_reason') is not None:
                        reason=choice['finish_reason']
                    stage='framing'
        stage='terminal'
        if not done or reason not in ('stop','tool_calls'):raise ValueError('Incomplete stream')
        stage='tool_sequence'
        if bool(calls)!=(reason=='tool_calls') or sorted(calls)!=list(range(len(calls))):raise ValueError('Invalid finish')
        normalized=[];seen=set()
        stage='tool_arguments'
        for index in range(len(calls)):
            item=calls[index]
            args=json.loads(item['arguments'])
            if (not item['id'] or item['id'] in seen or item['type']!='function' or not item['name'] or not isinstance(args,dict)):
                raise ValueError('Incomplete tool call')
            seen.add(item['id'])
            normalized.append({'id':item['id'],'type':'function','function':{'name':item['name'],'arguments':item['arguments']}})
        assistant={'role':'assistant','content':''.join(text_parts) or None}
        if normalized:assistant['tool_calls']=normalized
        return assistant,usage
    except GroqError:raise
    except (httpx.TimeoutException,TimeoutError):
        raise GroqError('Groq timed out. Check the cart before retrying.',classification='timeout') from None
    except httpx.RequestError:
        raise GroqError('Genie could not reach Groq. Check the connection and try again.',classification='connection_failure') from None
    except (ValueError,TypeError,KeyError,AttributeError):
        diagnostics.emit({'event':'provider_stream_parse_failure','stage':stage,
            'frame_count':min(frame_count,262145),'frame_bytes':min(frame_bytes,1048580),
            'terminal_marker':done,'finish_reason':reason if reason in ('stop','tool_calls','length') else 'other' if reason is not None else None,
            'tool_count':len(calls)})
        # Only a terminal stream with explicit numeric usage can settle the
        # durable provider reservation. Partial streams remain usage-unknown.
        reported=({key:usage[key] for key in ('prompt_tokens','completion_tokens')}
                  if done and all(type(usage.get(key)) is int and usage[key]>=0
                                  for key in ('prompt_tokens','completion_tokens')) else None)
        raise GroqError('The provider response was incomplete. Review the cart before continuing.',
                        classification='malformed_response',reported_usage=reported) from None


def provider_error_details(response):
    """Recognize only explicit fixed error codes; never retain provider text."""
    codes={'tool_use_failed','rate_limit_exceeded','insufficient_quota','billing_hard_limit_reached',
           'invalid_api_key','model_not_found','permission_denied','invalid_request_error','server_error'}
    code=None
    try:
        if len(response.content)<=16384:
            error=response.json().get('error')
            if isinstance(error,dict):
                for field in ('code','type'):
                    value=error.get(field)
                    if isinstance(value,str) and value in codes: code=value;break
    except (ValueError,TypeError,AttributeError): pass
    status=response.status_code
    if status==401 or code=='invalid_api_key': category='authentication_failure'
    elif code in {'insufficient_quota','billing_hard_limit_reached'} or status==402: category='quota_or_billing'
    elif code=='tool_use_failed' and status in (400,422): category='tool_call_generation_failure'
    elif code=='model_not_found': category='model_unavailable'
    elif status==403 or code=='permission_denied': category='permission_failure'
    elif status==429: category='rate_limit' if code=='rate_limit_exceeded' else 'rate_limit_or_quota'
    elif status in (400,422): category='invalid_request'
    elif 500<=status<=599: category='provider_server_failure'
    else: category='unknown_provider_failure'
    retry=response.headers.get('retry-after','')
    retry=int(retry) if retry.isascii() and retry.isdigit() and len(retry)<=6 else None
    return category,code,retry


async def complete(http, key, model, messages, tools):
    global authentication_failed
    if authentication_failed:
        raise GroqError("Groq rejected the configured credential. Check GROQ_API_KEY and restart Genie.",classification='authentication_failure')
    from backend import workflow_context
    execution=workflow_context.CURRENT.get()
    output_limit=execution.provider_output_limit(MAX_COMPLETION_TOKENS) if execution is not None else MAX_COMPLETION_TOKENS
    try:
        response = await asyncio.wait_for(http.post(
            COMPLETIONS_URL,
            headers={"Authorization": "Bearer " + key},
            json={
                "model": model,
                "messages": messages,
                "tools": tools,
                "tool_choice": "auto",
                "parallel_tool_calls": False,
                "max_completion_tokens": output_limit,
            },
        ), timeout=REQUEST_DEADLINE_SECONDS)
    except (httpx.TimeoutException, TimeoutError):
        raise GroqError("Groq timed out. Check the cart before retrying.",classification='timeout') from None
    except httpx.RequestError:
        raise GroqError("Genie could not reach Groq. Check the connection and try again.",classification='connection_failure') from None

    status = response.status_code
    category,code,retry=provider_error_details(response) if status!=200 else (None,None,None)
    metadata={'classification':category,'http_status':status,'code':code,'retry_after_seconds':retry}
    if status == 401:
        authentication_failed = True
        raise GroqError("Groq rejected the configured credential. Check GROQ_API_KEY and restart Genie.",**metadata)
    if status in (403, 404):
        raise GroqError("Groq denied access or could not find the configured GROQ_MODEL.",**metadata)
    if status == 429:
        retry_after = response.headers.get("retry-after", "")
        if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 6:
            seconds = int(retry_after)
            raise GroqError(
                f"Groq rate or quota limit reached. Groq suggests waiting {seconds} seconds. "
                "Review your cart before retrying; quota may take longer to reset.",**metadata
            )
        raise GroqError("Groq rate or quota limit reached. Wait and review your cart before retrying.",**metadata)
    if status in (400, 422):
        raise GroqError("Groq rejected the model or tool request. Check GROQ_MODEL and its tool support.",**metadata)
    if status != 200:
        raise GroqError("Groq could not complete the request. Check the cart before retrying.",**metadata)

    try:
        payload = response.json()
        diagnostics.emit({'event':'provider_response','provider':'groq',
                          'configured_model':diagnostics.model_id(model),
                          'reported_model':diagnostics.model_id(payload.get('model'))})
        choice, = payload["choices"]
        message = choice["message"]
        calls = message.get("tool_calls")
        if calls is None:
            calls = []
        content = message.get("content")
        if message["role"] != "assistant" or not isinstance(calls, list):
            raise ValueError()
        if content is not None and not isinstance(content, str):
            raise ValueError()
        reason = choice["finish_reason"]
        if diagnostics.COLLECTOR.get() is not None:
            diagnostics.emit({'event':'provider_completion','finish_reason':reason if reason in ('stop','tool_calls','length') else 'other',
                              'assistant_text':diagnostics.synthetic_text(content),
                              'input_tokens':payload.get('usage',{}).get('prompt_tokens') if isinstance(payload.get('usage'),dict) and type(payload.get('usage',{}).get('prompt_tokens')) is int else None,
                              'output_tokens':payload.get('usage',{}).get('completion_tokens') if isinstance(payload.get('usage'),dict) and type(payload.get('usage',{}).get('completion_tokens')) is int else None})
        if reason == "length":
            raise GroqError("Groq reached the response limit. Check the cart and try a shorter request.",classification='output_limit')
        if reason != ("tool_calls" if calls else "stop"):
            raise ValueError()
        normalized = []
        ids = set()
        for call in calls:
            call_id = call["id"]
            function = call["function"]
            if (call["type"] != "function" or not isinstance(call_id, str)
                    or not call_id or call_id in ids or not isinstance(function["name"], str)
                    or not isinstance(function["arguments"], str)):
                raise ValueError()
            ids.add(call_id)
            normalized.append({
                "id": call_id,
                "type": "function",
                "function": {"name": function["name"], "arguments": function["arguments"]},
            })
            if diagnostics.COLLECTOR.get() is not None:
                name=function['name']
                diagnostics.emit({'event':'provider_tool_proposal','tool':name if name in diagnostics.MEAL_TOOLS or name in diagnostics.TOOLS else 'other',
                                  'arguments':diagnostics.meal_arguments(function['arguments']) if name in diagnostics.MEAL_TOOLS else {'status':'omitted'}})
        assistant = {"role": "assistant", "content": content}
        if normalized:
            assistant["tool_calls"] = normalized
        usage = payload.get("usage")
        return assistant, usage if isinstance(usage, dict) else {}
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        diagnostics.emit({'event':'provider_parse_failure','classification':'malformed_response'})
        raise GroqError("Groq returned an invalid response. Check the cart before retrying.",classification='malformed_response',http_status=200) from None
