"""Groq Chat Completions transport for application-executed tools."""
import asyncio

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
    def __init__(self,message,*,classification='unknown_provider_failure',http_status=None,code=None,retry_after_seconds=None):
        super().__init__(message)
        self.classification=classification;self.http_status=http_status;self.code=code;self.retry_after_seconds=retry_after_seconds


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
