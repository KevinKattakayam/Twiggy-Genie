"""Bounded PostgreSQL Genie paths using authoritative MCP, not SQLite.

Discovery currently supports the explicit unfiltered request ``show me food``.
No model tool may place orders. Unsupported conversation remains unavailable;
this module does not imply durable workflow or checkout parity.
"""
import re
from hashlib import sha256
from fastapi import HTTPException
from starlette.responses import StreamingResponse
from backend import genie, postgres_app_storage as storage


def owner(s):
    genie.ensure_active(s)
    profile=storage.token_profile(s['token'])
    if not profile or profile.get('id') != s['uid']:
        raise HTTPException(401,'Session unavailable.')
    return s['uid'],sha256(s['token'].encode()).hexdigest()


def scope(s):
    uid,digest=owner(s)
    return storage.customer_scope(uid,digest)


async def chat(body,request,marker,sid):
    genie.guard(request,marker);s=genie.session_for(sid);owner(s)
    async def stream():
        async with s['lock']:
            try:owner(s)
            except HTTPException:
                yield genie.event('error',{'message':'Session ended. Sign in again.'});yield genie.event('done',{});return
            if not re.fullmatch(r'\s*(?:show\s+me\s+food|show\s+food|show\s+me\s+the\s+menu)\s*[.!?]?\s*',body.message,re.I):
                yield genie.event('text',{'text':'This PostgreSQL session can currently show food for your saved profile. Other requests are not executed here.'})
                yield genie.event('done',{'provider':'deterministic','mcp_calls':0});return
            yield genie.event('tool_started',{'label':'Searching eligible restaurants','tool':'search_restaurants'})
            try:
                async with genie.client(s['token']) as mcp:
                    result=await genie.call(mcp,'search_restaurants',{})
                if result.get('status')!='OK':
                    yield genie.event('tool_completed',{'label':'Searching eligible restaurants','tool':'search_restaurants','status':'REJECTED'})
                    yield genie.event('error',{'message':'Search could not be completed.'})
                else:
                    yield genie.event('tool_completed',{'label':'Searching eligible restaurants','tool':'search_restaurants','status':'OK'})
                    yield genie.event('recommendations',genie.public_data(result['data']))
                    yield genie.event('text',{'text':'These listings were checked against saved diet and allergen restrictions. Cart validation will check the budget and current facts. Availability is simulated and cross-contact cannot be ruled out.'})
                yield genie.event('done',{'provider':'deterministic','mcp_calls':1})
            except Exception:
                yield genie.event('error',{'message':'Search is unavailable. Please try again.'})
                yield genie.event('done',{'provider':'deterministic','mcp_calls':1})
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})


async def edit(body,request,marker,sid):
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        genie.ensure_active(s)
        if s.get('approval') in ('PLACEMENT_UNKNOWN','PLACING_ORDER'):raise HTTPException(409,'Check the earlier order first.')
        try:
            if body.cart_scope is None or body.cart_scope!=scope(s):raise HTTPException(409,'Session changed. Review the cart again.')
            raw=await request.json()
            if (body.operation not in ('add','set','remove') or type(raw.get('expected_cart_version')) is not int
                or ('quantity' in raw and type(raw['quantity']) is not int) or body.recommendation_context is not None):
                raise HTTPException(422,'A version-bound direct cart edit is required.')
            args={'dish_id':body.dish_id,'quantity':body.quantity,'operation':body.operation,
                  'expected_cart_version':body.expected_cart_version}
            if body.operation_id is not None:args['operation_id']=body.operation_id
            # The PostgreSQL direct operation is identified and revision-bound;
            # workflow_id is not lease authority and is not sent as one.
            genie.clear_pending(s)
            async with genie.client(s['token']) as mcp:
                result=await genie.call(mcp,'add_to_cart',args)
                cart=await genie.view(mcp)
            return {'result':genie.public_data(result),'cart':cart}
        except HTTPException:raise
        except Exception:raise HTTPException(503,'Cart outcome is unavailable. Check it before retrying.') from None


async def settle(body,request,marker,sid):
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        if body.cart_scope!=scope(s):raise HTTPException(409,'Session changed. Sign back into the original account.')
        try:
            async with genie.client(s['token']) as mcp:
                result=await genie.call(mcp,'add_to_cart',{'dish_id':'','operation':'fence'})
            if result.get('status')!='OK':return {'status':'UNKNOWN','message':'The cart check is unavailable.'}
            genie.clear_pending(s)
            return {'status':'OK','cart':genie.public_data(result['data']),
                    'message':'Current cart checked. Earlier versioned edits cannot apply later.'}
        except Exception:return {'status':'UNKNOWN','message':'The cart check did not complete.'}


async def reconcile(operation_id,request,marker,sid):
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        try:
            uid,digest=owner(s); result=storage.fence_cart(uid,digest,operation_id)
            return {'status':result['status'],'operation_id':operation_id}
        except storage.Rejected:raise HTTPException(422,'Invalid operation or unavailable session.') from None
        except HTTPException:raise
        except Exception:raise HTTPException(503,'Operation outcome unavailable.') from None
