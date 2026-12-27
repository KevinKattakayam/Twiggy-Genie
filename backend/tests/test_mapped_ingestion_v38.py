"""Mapped source anomalies remain visible and fail closed through MCP."""
import asyncio
import json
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

ROOT=Path(__file__).resolve().parents[2]


class MappedIngestionHTTPTest(unittest.TestCase):
    def test_import_audit_and_official_mcp_enforce_unique_ownership(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);db=root/'catalog.sqlite3'
            fields=('id','name','city','cuisine','open')
            mapping={'entities':{'restaurant':{k:k for k in fields},'dish':{k:k for k in
                     ('id','restaurant_id','name','kind','price_paise','allergens','available')}}}
            venue=lambda ident,name:{'id':ident,'name':name,'city':'Nouvéau','cuisine':'Mezze','open':True}
            dish=lambda ident,owner:{'id':ident,'restaurant_id':owner,'name':'Meal '+ident,'kind':'veg',
                                     'price_paise':12500,'allergens':[],'available':True}
            inputs={'mapping':mapping,'restaurants':[venue('dup','Alpha'),venue('dup','Beta'),venue('valid-venue','Gamma')],
                    'dishes':[dish('ambiguous','dup'),dish('orphan','unknown'),dish('good','valid-venue')]}
            for name,value in inputs.items():(root/(name+'.json')).write_text(json.dumps(value))
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping',str(root/'mapping.json'),'--restaurants',str(root/'restaurants.json'),
                '--dishes',str(root/'dishes.json'),'--source','v38-independent','--availability','strict',
                '--database',str(db),'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            audit=json.loads((root/'audit.json').read_text())['audit']
            self.assertEqual((audit['dishes_input'],audit['dishes_accepted']),(3,1))
            self.assertEqual((audit['rejected']['dish_unknown_restaurant'],audit['rejected']['dish_ambiguous_restaurant']),(1,1))
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'v38-independent',
                 'TWIGGY_PROVIDER':'demo','TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
                '--port',str(port),'--ws','none','--no-access-log'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    if process.poll() is not None:self.fail('Application exited')
                    try:
                        if httpx.get(base+'/ready',timeout=.3,trust_env=False).status_code==200:break
                    except httpx.HTTPError:pass
                    time.sleep(.1)
                else:self.fail('Application not ready')
                token=httpx.post(base+'/api/eval/token',json={'city':'Nouve\u0301au','diet':'veg','allergens':[],
                                 'budget':500},trust_env=False).json()['token']
                async def exercise():
                    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},trust_env=False) as http:
                        async with streamable_http_client(base+'/mcp',http_client=http) as (read,write,_):
                            async with ClientSession(read,write) as client:
                                await client.initialize()
                                async def call(name,args):return (await client.call_tool(name,args)).structuredContent
                                menu=await call('get_menu',{'restaurant_id':'valid-venue'})
                                self.assertEqual(menu['status'],'OK')
                                self.assertEqual([d['id'] for d in menu['data']['dishes']],['good'])
                                for identifier in ('orphan','ambiguous'):
                                    self.assertEqual((await call('add_to_cart',{'dish_id':identifier}))['status'],'NOT_FOUND')
                                self.assertEqual((await call('add_to_cart',{'dish_id':'good'}))['status'],'OK')
                                self.assertEqual((await call('preview_order',{}))['status'],'OK')
                asyncio.run(exercise())
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()


if __name__=='__main__':unittest.main()
