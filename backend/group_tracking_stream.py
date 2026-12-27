"""Bounded, authenticated status streams for simulated group orders."""
import asyncio

from fastapi import APIRouter, Cookie, HTTPException, Request
from starlette.responses import StreamingResponse
from anyio import CapacityLimiter, to_thread

from backend import commerce, group_checkout, group_fractional_checkout, genie

router = APIRouter(prefix='/api/genie')
STATUS_WORKERS = CapacityLimiter(4)


async def _wait():
    await asyncio.sleep(5)


async def _stream(group_id, reference, request, cookie, fractional):
    if not group_id or len(group_id) > 120 or not reference or len(reference) > 120:
        raise HTTPException(422, 'Invalid order reference.')
    function = group_fractional_checkout.inspect if fractional else group_checkout.track

    def read():
        result = genie.group_authorized_call(function, cookie, group_id, reference)
        return result['order'] if fractional else result

    first = await to_thread.run_sync(read, limiter=STATUS_WORKERS)  # Authorize before streaming headers.

    async def events():
        current = first
        last = None
        last_partitions = None
        for _ in range(12):
            if await request.is_disconnected():
                return
            if current is None:
                try:
                    # Recheck account and order authority for every read.
                    # Fractional receipts retain historical purchaser access;
                    # standard group tracking also requires current membership.
                    current = await to_thread.run_sync(read, limiter=STATUS_WORKERS)
                except Exception:
                    yield genie.event('error', {'message':'Group order status unavailable.'})
                    return
            state = current.get('state')
            if state not in (*commerce.STATES, 'CANCELLED'):
                yield genie.event('error', {'message':'Group order status unavailable.'})
                return
            if last in commerce.STATES and state in commerce.STATES and commerce.STATES.index(state) < commerce.STATES.index(last):
                yield genie.event('error', {'message':'Group order status unavailable.'})
                return
            partitions = tuple((entry['restaurant_id'],entry['state'])
                               for entry in current.get('restaurant_orders',[]))
            if state != last or partitions != last_partitions:
                payload = {'state':state, 'simulated':True}
                if partitions:
                    payload['restaurant_orders'] = [{'restaurant_id':venue,'state':status}
                                                    for venue,status in partitions]
                yield genie.event('status', payload)
                last = state
                last_partitions = partitions
            if state in {'CANCELLED', 'DELIVERED'}:
                return
            yield ': keep-alive\n\n'
            await _wait()
            current = None

    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control':'no-store', 'X-Accel-Buffering':'no'})


@router.get('/groups/{group_id}/orders/{order_id}/events')
async def group_order_events(group_id: str, order_id: str, request: Request,
                             twiggy_session: str | None = Cookie(default=None)):
    return await _stream(group_id, order_id, request, twiggy_session, False)


@router.get('/groups/{group_id}/fractional-checkout/{checkout_id}/events')
async def shared_order_events(group_id: str, checkout_id: str, request: Request,
                              twiggy_session: str | None = Cookie(default=None)):
    return await _stream(group_id, checkout_id, request, twiggy_session, True)
