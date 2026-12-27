"""External MCP smoke using two fresh eval identities and optional simulated checkout."""
import argparse
import asyncio
from contextlib import AsyncExitStack
import os
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

TOOLS = {'search_restaurants','get_menu','add_to_cart','view_cart','preview_order','place_order','track_order','cancel_order'}
PROFILE = {'diet':os.environ.get('TWIGGY_MCP_SMOKE_DIET','veg'),
           'allergens':[a.strip() for a in os.environ.get('TWIGGY_MCP_SMOKE_ALLERGENS','peanut').split(',') if a.strip()],
           'city':os.environ.get('TWIGGY_MCP_SMOKE_CITY','Pune'),
           'budget':int(os.environ.get('TWIGGY_MCP_SMOKE_BUDGET','500'))}

async def tool(session, name, arguments, expected='OK'):
    result = await session.call_tool(name, arguments)
    if result.isError or not result.structuredContent or result.structuredContent.get('status') != expected:
        raise RuntimeError(f'Unexpected {name} status.')
    return result.structuredContent['data']


async def simulated_checkout(owner, stranger, restaurants):
    for restaurant in restaurants:
        matching = {item['id']: item['price_paise'] for item in restaurant['matching_dishes']}
        menu = await tool(owner, 'get_menu', {'restaurant_id':restaurant['id']})
        dish = next((item for item in menu['dishes']
                     if item['id'] in matching and matching[item['id']] == item['price_paise']
                     and item['price_paise'] <= PROFILE['budget'] * 100), None)
        if dish is not None:
            break
    else:
        raise RuntimeError('No eligible smoke dish within the evaluator budget.')

    await tool(owner, 'add_to_cart', {'dish_id':dish['id']})
    cart = await tool(owner, 'view_cart', {})
    if (len(cart['items']) != 1 or cart['items'][0]['dish_id'] != dish['id']
            or cart['items'][0]['quantity'] != 1 or cart['total_paise'] != dish['price_paise']):
        raise RuntimeError('Owner cart does not match the verified menu selection.')
    if (await tool(stranger, 'view_cart', {}))['items']:
        raise RuntimeError('The second identity has a nonempty cart after the first identity edited theirs.')
    preview = await tool(owner, 'preview_order', {})
    if preview['preview'] != cart:
        raise RuntimeError('Checkout preview differs from the reviewed cart.')
    arguments = {'confirmation_id':preview['confirmation_id']}
    await tool(stranger, 'place_order', arguments, expected='REJECTED')
    if preview['high_value_acknowledgement_required']:
        await tool(owner, 'place_order', arguments, expected='REJECTED')
        arguments = {**arguments, 'high_value_acknowledged_total_paise':cart['total_paise']}
    order = await tool(owner, 'place_order', arguments)
    if order.get('retry') or order.get('simulated') is not True or order.get('snapshot') != cart:
        raise RuntimeError('Placement did not create the reviewed simulated order.')
    confirmation = {'confirmation_id':preview['confirmation_id']}
    order_ref = {'order_id':order['order_id']}
    lookup = await tool(owner, 'track_order', confirmation)
    if lookup['order_id'] != order['order_id'] or not lookup.get('timeline'):
        raise RuntimeError('Owner confirmation lookup did not return the placed order and timeline.')
    await tool(stranger, 'track_order', confirmation, expected='NOT_FOUND')
    await tool(stranger, 'cancel_order', order_ref, expected='REJECTED')
    retry = await tool(owner, 'place_order', arguments)
    if not retry.get('retry') or retry['order_id'] != order['order_id']:
        raise RuntimeError('Placement retry returned a different order.')
    cancelled = await tool(owner, 'cancel_order', order_ref)
    if cancelled['state'] != 'CANCELLED' or (await tool(owner, 'track_order', order_ref))['state'] != 'CANCELLED':
        raise RuntimeError('Expected a cancelled simulated order.')


async def main(base, allow_http, checkout=False):
    url = urlsplit(base)
    if not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ('','/'):
        raise ValueError('Supply an origin without credentials, path, query, or fragment.')
    if url.scheme != 'https' and not (allow_http and url.scheme == 'http' and url.hostname in {'127.0.0.1','localhost','::1'}):
        raise ValueError('HTTPS is required, except for explicitly enabled loopback testing.')
    base = base.rstrip('/')
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as http:
        ready = await http.get(base+'/ready')
        ready.raise_for_status()
        if ready.json().get('status') != 'ready':
            raise RuntimeError('Application readiness was not confirmed.')
        tokens = []
        user_ids = set()
        for _ in range(2):
            response = await http.post(base+'/api/eval/token',json=PROFILE)
            response.raise_for_status()
            if response.status_code != 201 or response.headers.get('cache-control') != 'no-store':
                raise RuntimeError('Unexpected evaluation token response.')
            token = response.json()['token']
            tokens.append(token)
            authenticated = await http.get(base+'/api/profile', headers={'Authorization':'Bearer '+token})
            authenticated.raise_for_status()
            profile = authenticated.json()
            if any(profile.get(key) != value for key, value in PROFILE.items()):
                raise RuntimeError('Evaluation identity profile differs from the request.')
            user_ids.add(profile['id'])
        if tokens[0] == tokens[1] or len(user_ids) != 2:
            raise RuntimeError('Evaluation identities are not fresh.')
        rejected = await http.post(base+'/mcp')
        if rejected.status_code not in (401,403):
            raise RuntimeError('Unauthenticated MCP request was not rejected.')
    async with AsyncExitStack() as stack:
        sessions = []
        for token in tokens:
            http = await stack.enter_async_context(httpx.AsyncClient(
                headers={'Authorization':'Bearer '+token},timeout=20,follow_redirects=False,
            ))
            read, write, _ = await stack.enter_async_context(streamable_http_client(base+'/mcp',http_client=http))
            session = await stack.enter_async_context(ClientSession(read,write))
            await session.initialize()
            listing = await session.list_tools()
            if {tool.name for tool in listing.tools} != TOOLS:
                raise RuntimeError('Required tool names differ.')
            if not all(tool.inputSchema and tool.outputSchema for tool in listing.tools):
                raise RuntimeError('A tool schema is missing.')
            if (await tool(session, 'view_cart', {}))['items']:
                raise RuntimeError('Fresh user cart was not empty.')
            sessions.append(session)
        restaurants = (await tool(sessions[0], 'search_restaurants', {}))['restaurants']
        if checkout:
            await simulated_checkout(*sessions, restaurants)
    print('PASS: readiness, fresh eval identities, unauthorized rejection, SDK schemas, and isolated carts.')
    if checkout:
        print('PASS: simulated checkout, cross-user denial, owner lookup, idempotent retry, and cancellation.')

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('origin',help='HTTPS staging origin')
    parser.add_argument('--allow-loopback-http',action='store_true')
    parser.add_argument('--simulated-checkout',action='store_true',help='Place and cancel an order for a fresh eval user on authorized synthetic staging.')
    args=parser.parse_args()
    try:
        asyncio.run(main(args.origin,args.allow_loopback_http,args.simulated_checkout))
    except Exception as exc:
        # HTTP exceptions can include sensitive URLs and headers. Emit only type.
        parser.exit(1, 'Smoke failed: '+type(exc).__name__+'\n')
