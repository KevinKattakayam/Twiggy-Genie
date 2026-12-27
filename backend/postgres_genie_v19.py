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


async def preview(request,marker,sid):
    """Create a customer review through official MCP; preview grants no approval."""
    from backend import postgres_genie_checkout as checkout
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        uid,digest=owner(s)
        if checkout.pending(uid,digest):return {'status':'BLOCKED','message':'Check the earlier order outcome first.'}
        genie.clear_pending(s)
        try:
            async with genie.client(s['token']) as mcp: result=await genie.call(mcp,'preview_order',{})
        except Exception:raise HTTPException(503,'Preview unavailable. Check the cart before retrying.') from None
        if result.get('status')!='OK':return {'status':'REJECTED','message':result.get('message','Preview unavailable.')}
        import secrets
        s['pending']={**result['data'],'review_id':secrets.token_urlsafe(18)};s['approval']='AWAITING_ORDER_APPROVAL'
        return {'status':'OK','approval':s['approval'],'preview':genie.public_data(s['pending'])}


async def decline(body,request,marker,sid):
    from backend import postgres_genie_checkout as checkout
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        uid,digest=owner(s)
        if checkout.pending(uid,digest):return {'status':'BLOCKED','message':'Check the earlier order outcome first.'}
        if body and body.review_id and body.review_id!=(s.get('pending') or {}).get('review_id'):
            return {'status':'REJECTED','message':'This review is no longer current.'}
        genie.clear_pending(s);return {'status':'OK'}


async def approve(body,request,marker,sid):
    """Persist a dispatch fence, then place only after an explicit customer action."""
    import asyncio,secrets
    from backend import postgres_genie_checkout as checkout
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        uid,digest=owner(s)
        if s['approval'] not in {'AWAITING_ORDER_APPROVAL','AWAITING_HIGH_VALUE_APPROVAL'} or genie.expired(s):
            genie.clear_pending(s);return {'status':'REJECTED','message':'No current preview to approve.'}
        stage='order' if s['approval']=='AWAITING_ORDER_APPROVAL' else 'high_value'
        if body.stage!=stage or not body.review_id or body.review_id!=s['pending'].get('review_id'):
            return {'status':'REJECTED','message':'This approval step is no longer current.'}
        pending=s['pending']
        if stage=='order' and pending['high_value_acknowledgement_required']:
            pending['review_id']=secrets.token_urlsafe(18);s['approval']='AWAITING_HIGH_VALUE_APPROVAL'
            return {'status':'OK','approval':s['approval'],'preview':genie.public_data(pending)}
        try:checkout.prepare(uid,digest,pending['confirmation_id'],body.review_id,sid)
        except storage.Rejected:return {'status':'REJECTED','message':'The preview is unavailable or an earlier order needs checking.'}
        except Exception:return {'status':'REJECTED','message':'Could not record the approval. No placement was attempted.'}
        s['approval']='PLACING_ORDER';args={'confirmation_id':pending['confirmation_id']}
        if stage=='high_value':args['high_value_acknowledged_total_paise']=pending['preview']['total_paise']
        try:
            async with genie.client(s['token']) as mcp:
                result=await genie.call(mcp,'place_order',args)
                if result.get('status')!='OK':
                    outcome=checkout.reconcile(uid,digest,review=body.review_id,stage_session=sid)
                    if outcome.get('status')=='NOT_COMMITTED':
                        genie.clear_pending(s);return {'status':'REJECTED','message':'Placement was not committed. Review the cart again.'}
                    s['approval']='PLACEMENT_UNKNOWN';return {'status':'UNKNOWN','message':'Check the order outcome before continuing.'}
                observed=checkout.reconcile(uid,digest,review=body.review_id,stage_session=sid)
                if observed.get('status')!='OK' or observed.get('order_id')!=result.get('data',{}).get('order_id'):
                    s['approval']='PLACEMENT_UNKNOWN';return {'status':'UNKNOWN','message':'Check the order outcome before continuing.'}
                order=await genie.call(mcp,'track_order',{'order_id':observed['order_id']})
                if order.get('status')!='OK':
                    s['approval']='PLACEMENT_UNKNOWN';return {'status':'UNKNOWN','message':'Check the order outcome before continuing.'}
                s['order_id']=observed['order_id'];s['approval']='ORDER_PLACED';s['pending']=None
                try:cart=await genie.view(mcp)
                except Exception:cart=None
                return {'status':'OK','approval':'ORDER_PLACED','order':genie.public_data(order['data']),'cart':cart}
        except asyncio.CancelledError:
            s['approval']='PLACEMENT_UNKNOWN';raise
        except Exception:
            s['approval']='PLACEMENT_UNKNOWN';return {'status':'UNKNOWN','message':'The placement response was interrupted. Check its outcome.'}


async def recover(request,marker,sid,*,review=None):
    """Recover by authoritative confirmation hash, never dispatch placement."""
    from backend import postgres_genie_checkout as checkout
    genie.guard(request,marker);s=genie.session_for(sid)
    async with s['lock']:
        uid,digest=owner(s)
        try:
            result=checkout.reconcile(uid,digest,review=review,stage_session=sid if review is not None else None)
            if result['status']=='NOT_COMMITTED':
                genie.clear_pending(s)
                return {'status':'NOT_COMMITTED','message':'The earlier placement was fenced without an order. Review the cart again.'}
            if result['status']!='OK':return {'status':result['status'],'message':'Order outcome is unavailable or remains unknown.'}
            async with genie.client(s['token']) as mcp: observed=await genie.call(mcp,'track_order',{'order_id':result['order_id']})
            if observed.get('status')!='OK':return {'status':'UNKNOWN','message':'Order status is unavailable. Check again.'}
            s['order_id']=result['order_id'];s['approval']='ORDER_PLACED';s['pending']=None
            return {'status':'OK','order':genie.public_data(observed['data']),'read_only':True}
        except Exception:return {'status':'UNKNOWN','message':'Order outcome is unavailable. Check again before placing another order.'}


async def order(action,body,request,marker,sid):
    import secrets
    genie.guard(request,marker);s=genie.session_for(sid)
    if action not in ('track','cancel'):raise HTTPException(404,'Unknown action')
    async with s['lock']:
        owner(s)
        try:
            async with genie.client(s['token']) as mcp:
                args={'order_id':body.order_id}
                if action=='cancel':args['operation_id']=secrets.token_urlsafe(18)
                result=await genie.call(mcp,action+'_order',args)
            return genie.public_data(result)
        except Exception:
            if action=='cancel':return {'status':'UNKNOWN','message':'Cancellation may have completed. Check order status before trying again.'}
            raise HTTPException(503,'Order status unavailable.') from None
