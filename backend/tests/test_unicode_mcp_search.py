"""Unicode-equivalent search against a separate real MCP server and catalog."""
import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from tools.import_catalog import _database


class UnicodeMCPSearchTest(unittest.TestCase):
    def test_equivalent_unicode_filters_on_live_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / 'catalog.sqlite3')
            catalog = {'availability_policy':'strict', 'restaurants':[
                {'id':'venue','name':'Café Sample','city':'Testville','cuisine':'Fusion',
                 'open':True,'rating':4,'dishes':[{'id':'dish','name':'Crème Bowl',
                 'kind':'veg','jain_friendly':True,'allergens':[],'price_paise':10000,
                 'available':True,'prep_minutes':10,'spice_level':2}]}]}
            _database(database,catalog,'unicode-test','fixture')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_CATALOG_SOURCE':'unicode-test',
                 'TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
                                      '--port',str(port),'--no-access-log'],env=env,
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,trust_env=False,timeout=1) as http:
                    for _ in range(100):
                        if process.poll() is not None: self.fail('Server exited before readiness')
                        try:
                            if http.get('/ready').status_code==200: break
                        except httpx.HTTPError: pass
                        time.sleep(.1)
                    else: self.fail('Server not ready')
                    response=http.post('/api/eval/token',json={'city':'Testville','diet':'veg','allergens':[],'budget':500})
                    response.raise_for_status(); token=response.json()['token']
                async def run():
                    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False) as http:
                        async with streamable_http_client(base+'/mcp',http_client=http) as (read,write,_):
                            async with ClientSession(read,write) as client:
                                await client.initialize()
                                for arguments in ({'query':'cafe\u0301'}, {'food_query':'cre\u0300me'},
                                                  {'restaurant_query':'cafe\u0301','cuisine':'FUSION'}):
                                    result=await client.call_tool('search_restaurants',arguments)
                                    self.assertFalse(result.isError)
                                    restaurants=result.structuredContent['data']['restaurants']
                                    self.assertEqual([d['id'] for r in restaurants for d in r['matching_dishes']],['dish'])
                asyncio.run(run())
            finally:
                process.terminate()
                try: process.wait(timeout=10)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
