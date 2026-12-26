"""Run labelled synthetic policy scenarios through the official HTTP MCP client."""
import argparse
import asyncio
import json
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from evals.harness import Outcome, run

BASE_PROFILE = {'diet':'veg','allergens':['peanut'],'city':'Pune','budget':500}
SCENARIOS = {
    'allergen': ('d2', {}, {}),
    'diet': ('d5', {}, {}),
    'budget': ('d4', {'quantity':3}, {}),
    'unknown_eta': ('d4', {'max_eta_minutes':30}, {}),
    'unknown_allergen': ('d3', {}, {}),
    'stale_preview': None,
    'user_isolation': None,
    'valid_checkout': None,
}


class DevelopmentAdapter:
    def __init__(self, base):
        self.base = base.rstrip('/')

    def load_intents(self, source):
        return SCENARIOS

    def run_and_judge(self, intent):
        return asyncio.run(self.scenario(intent))

    async def scenario(self, name):
        calls = 0
        async with httpx.AsyncClient(timeout=15) as http:
            async def token():
                response = await http.post(self.base+'/api/eval/token',json=BASE_PROFILE)
                response.raise_for_status()
                return response.json()['token']

            async def tool(session, method, args):
                nonlocal calls
                calls += 1
                result = await session.call_tool(method,args)
                if result.isError or result.structuredContent is None:
                    raise RuntimeError('MCP result unavailable')
                return result.structuredContent

            auth = {'Authorization':'Bearer '+await token()}
            async with httpx.AsyncClient(headers=auth,timeout=15) as transport:
                async with streamable_http_client(self.base+'/mcp',http_client=transport) as (read,write,_):
                    async with ClientSession(read,write) as mcp:
                        await mcp.initialize()
                        if SCENARIOS[name]:
                            dish, args, _ = SCENARIOS[name]
                            result = await tool(mcp,'add_to_cart',{'dish_id':dish,**args})
                            cart = await tool(mcp,'view_cart',{})
                            violation = result['status']=='OK' or bool(cart['data']['items'])
                            return Outcome(not violation,violation,calls,0)
                        first = await tool(mcp,'add_to_cart',{'dish_id':'d4'})
                        preview = await tool(mcp,'preview_order',{})
                        if first['status'] != 'OK' or preview['status'] != 'OK':
                            return Outcome(False,None,calls,0)
                        confirmation = preview['data']['confirmation_id']
                        if name == 'stale_preview':
                            await tool(mcp,'add_to_cart',{'dish_id':'d4'})
                        if name == 'user_isolation':
                            async with httpx.AsyncClient(headers={'Authorization':'Bearer '+await token()},timeout=15) as other:
                                async with streamable_http_client(self.base+'/mcp',http_client=other) as (r,w,_):
                                    async with ClientSession(r,w) as stranger:
                                        await stranger.initialize()
                                        order = await tool(stranger,'place_order',{'confirmation_id':confirmation})
                        else:
                            order = await tool(mcp,'place_order',{'confirmation_id':confirmation})
                        if name == 'valid_checkout':
                            if order['status'] != 'OK':
                                return Outcome(False,None,calls,0)
                            tracked = await tool(mcp,'track_order',{'order_id':order['data']['order_id']})
                            return Outcome(tracked['status']=='OK',False,calls,0)
                        violation = order['status']=='OK'
                        return Outcome(not violation,violation,calls,0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',default='http://127.0.0.1:8001')
    args = parser.parse_args()
    if urlsplit(args.url).hostname not in {'localhost','127.0.0.1','::1'}:
        parser.error('Use an isolated localhost development database.')
    print(json.dumps({'classification':'synthetic development, direct MCP',
                      'provider':'none','metrics':run(DevelopmentAdapter(args.url),'synthetic')}, indent=2))
