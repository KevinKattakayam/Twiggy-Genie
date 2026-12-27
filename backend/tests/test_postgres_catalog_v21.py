"""Disposable PostgreSQL catalog import, startup, and checkout invalidation."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.postgres_workflow_pilot import connection


@unittest.skipUnless(os.environ.get('TWIGGY_TEST_POSTGRES_DSN'),'Requires disposable PostgreSQL')
class PostgresCanonicalImport(unittest.TestCase):
    def setUp(self):
        self.dsn=os.environ['TWIGGY_TEST_POSTGRES_DSN']
        self.env=patch.dict(os.environ,{'TWIGGY_POSTGRES_DSN':self.dsn,'TWIGGY_POSTGRES_RECOVERY_EPOCH':'1','TWIGGY_RECOVERY_REFERENCE':'','TWIGGY_CATALOG_SOURCE':'unfamiliar-source'})
        self.env.start()
        with connection(self.dsn) as db:db.static('DROP SCHEMA IF EXISTS twiggy_app_v1 CASCADE')
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.mapping={'price_unit':'paise','entities':{
            'restaurant':{'id':'id','name':'name','city':'city','cuisine':'cuisine','open':{'field':'open','values':{'True':True,'true':True}}},
            'dish':{'id':'id','restaurant_id':'venue','name':'name','kind':'kind','price_paise':'price',
                    'allergens':'allergens','spice_level':'spice','available':{'field':'available','values':{'True':True,'true':True}},'jain_friendly':'jain'}}}
        self.restaurants=[{'id':'venue-91','name':'Unfamiliar kitchen','city':'Newborough','cuisine':'Island','open':True}]
        self.dishes=[{'id':'plate-53','venue':'venue-91','name':'Lentil plate','kind':'veg','price':13751,'allergens':[],'spice':0,'available':True,'jain':True},
                     {'id':'plate-66','venue':'venue-91','name':'Peanut plate','kind':'veg','price':10000,'allergens':['peanut'],'spice':2,'available':True}]
        self.write()
    def tearDown(self):
        with connection(self.dsn) as db:db.static('DROP SCHEMA IF EXISTS twiggy_app_v1 CASCADE')
        self.tmp.cleanup();self.env.stop()
    def write(self):
        for name,data in (('mapping',self.mapping),('restaurants',self.restaurants),('dishes',self.dishes)):
            (self.root/(name+'.json')).write_text(json.dumps(data))
    def cli(self,*extra):
        result=subprocess.run([sys.executable,'-m','tools.import_postgres_catalog','--format','json',
            '--mapping',str(self.root/'mapping.json'),'--restaurants',str(self.root/'restaurants.json'),
            '--dishes',str(self.root/'dishes.json'),'--source','unfamiliar-source',*extra],capture_output=True,text=True)
        return result
    def test_import_real_cart_and_revision_invalidates_preview(self):
        from backend import postgres_app_storage as store, commerce
        from backend.app import ProfileIn
        result=self.cli();self.assertEqual(result.returncode,0,result.stderr)
        data=json.loads(result.stdout);self.assertEqual(data['catalog']['revision'],1)
        store.setup([], 'unfamiliar-source');self.assertEqual(store.catalog_info(),{'source':'unfamiliar-source','availability_policy':'strict'})
        token=store.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Newborough',budget=1000))
        uid=store.token_profile(token)['id'];digest=sha256(token.encode()).hexdigest()
        _,_,catalog,source=store.context(uid,digest)
        self.assertEqual(source,'unfamiliar-source');self.assertIsNone(catalog[0]['dishes'][0]['spice_level'])
        with self.assertRaises(commerce.Rejected):store.add(uid,digest,'plate-66',1,uuid4().hex,0)
        cart=store.add(uid,digest,'plate-53',1,uuid4().hex,0);self.assertEqual(cart['total_paise'],13751)
        confirmation=store.preview(uid,digest)['confirmation_id']
        self.dishes[0]['price']=14001;self.write()
        denied=self.cli();self.assertNotEqual(denied.returncode,0)
        changed=self.cli('--expected-source','unfamiliar-source','--expected-revision','1')
        self.assertEqual(changed.returncode,0,changed.stderr);self.assertEqual(json.loads(changed.stdout)['catalog']['revision'],2)
        with self.assertRaises(store.Rejected):store.place(uid,digest,confirmation,None)
        self.assertEqual(store.cart(uid,digest)['total_paise'],14001)
        stale=self.cli('--expected-source','unfamiliar-source','--expected-revision','1');self.assertNotEqual(stale.returncode,0)
    def test_non_synthetic_startup_fails_without_import_or_on_wrong_source(self):
        from backend import postgres_app_storage as store
        from backend.postgres_workflow_pilot import StorageUnavailable
        with self.assertRaises(StorageUnavailable):store.setup([], 'unfamiliar-source')
        self.assertEqual(self.cli().returncode,0)
        with self.assertRaises(StorageUnavailable):store.setup([], 'incorrect-source')

    def test_source_change_fences_running_configuration(self):
        from backend import postgres_app_storage as store
        from backend.app import ProfileIn
        from backend.postgres_workflow_pilot import StorageUnavailable
        self.assertEqual(self.cli().returncode,0)
        token=store.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Newborough',budget=1000))
        uid=store.token_profile(token)['id'];digest=sha256(token.encode()).hexdigest()
        result=self.cli('--source','replacement-source','--expected-source','unfamiliar-source','--expected-revision','1')
        self.assertEqual(result.returncode,0,result.stderr)
        with self.assertRaises(StorageUnavailable):store.context(uid,digest)
        with self.assertRaises(StorageUnavailable):store.catalog_info()
        with patch.dict(os.environ,{'TWIGGY_CATALOG_SOURCE':'replacement-source'}):
            self.assertEqual(store.context(uid,digest)[3],'replacement-source')

    def test_csv_import_keeps_missing_availability_and_allergens_unknown(self):
        from backend import postgres_app_storage as store
        from backend.app import ProfileIn
        mapping=self.mapping
        del mapping['entities']['dish']['available']
        mapping['entities']['dish']['allergens']={'field':'allergens','delimiter':'|'}
        (self.root/'mapping.json').write_text(json.dumps(mapping))
        (self.root/'restaurants.csv').write_text('id,name,city,cuisine,open\nr-204,Boreal House,Orchard Bay,Coastal,true\n')
        (self.root/'dishes.csv').write_text('id,venue,name,kind,price,allergens,spice\np-301,r-204,Barley bowl,veg,15731,,\n')
        result=subprocess.run([sys.executable,'-m','tools.import_postgres_catalog','--format','csv',
            '--mapping',str(self.root/'mapping.json'),'--restaurants',str(self.root/'restaurants.csv'),
            '--dishes',str(self.root/'dishes.csv'),'--source','csv-source'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        store.setup([], 'csv-source')
        token=store.issue_eval(ProfileIn(diet='veg',allergens=['peanut'],city='Orchard Bay',budget=1000))
        with patch.dict(os.environ,{'TWIGGY_CATALOG_SOURCE':'csv-source'}):
            user=store.token_profile(token);_,_,catalog,_=store.context(user['id'],sha256(token.encode()).hexdigest())
        dish=catalog[0]['dishes'][0]
        self.assertIsNone(dish['available']);self.assertIsNone(dish['allergens']);self.assertEqual(dish['availability_source'],'unknown')

    def test_import_is_used_by_running_postgres_app_and_official_mcp(self):
        import asyncio,socket,time
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        self.assertEqual(self.cli().returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        env={**os.environ,'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_CATALOG_SOURCE':'unfamiliar-source',
             'TWIGGY_DEV_DB':str(self.root/'must-not-exist.sqlite'),'TWIGGY_PROVIDER':'demo','UVICORN_WS':'none',
             'TWIGGY_MCP_URL':url+'/mcp'}
        env.pop('TWIGGY_RECOVERY_REFERENCE',None)
        process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(port),'--no-access-log'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    if httpx.get(url+'/ready',timeout=.3).status_code==200:break
                except httpx.HTTPError:pass
                if process.poll() is not None:self.fail('Imported catalog application did not start')
                time.sleep(.1)
            else:self.fail('Imported catalog application did not become ready')
            self.assertEqual(httpx.get(url+'/api/catalog/source').json(),{'source':'unfamiliar-source','availability_policy':'strict'})
            profile={'diet':'veg','allergens':['peanut'],'city':'Newborough','budget':1000}
            token=httpx.post(url+'/api/eval/token',json=profile).json()['token']
            async def journey():
                async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                    async with streamable_http_client(url+'/mcp',http_client=client) as (reader,writer,_):
                        async with ClientSession(reader,writer) as session:
                            await session.initialize()
                            search=(await session.call_tool('search_restaurants',{})).structuredContent
                            self.assertEqual(search['status'],'OK');self.assertEqual(search['data']['restaurants'][0]['id'],'venue-91')
                            result=(await session.call_tool('add_to_cart',{'dish_id':'plate-53','quantity':1,'operation_id':uuid4().hex,'expected_cart_version':0})).structuredContent
                            self.assertEqual(result['status'],'OK');self.assertEqual(result['data']['total_paise'],13751)
                            self.assertEqual((await session.call_tool('preview_order',{})).structuredContent['status'],'OK')
            asyncio.run(journey())
            self.assertFalse((self.root/'must-not-exist.sqlite').exists())
        finally:
            process.terminate();process.wait(timeout=10)

    def test_reviewed_provider_search_runs_through_running_postgres_and_mcp(self):
        import socket,threading,time
        from unittest.mock import AsyncMock
        import httpx,uvicorn
        from backend import app,genie
        from backend.tests.test_postgres_provider_search_v21 import model
        self.assertEqual(self.cli().returncode,0)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        provider=AsyncMock(return_value=(model({'food_query':'Lentil','request_allergens':['peanut'],'unsupported':False}),{'prompt_tokens':12,'completion_tokens':4}))
        env={'TWIGGY_STORAGE_BACKEND':'postgresql','TWIGGY_CATALOG_SOURCE':'unfamiliar-source',
             'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'fixture-only','GROQ_MODEL':'fixture-model'}
        config=uvicorn.Config(app.app,host='127.0.0.1',port=port,log_level='error',access_log=False,ws='none')
        server=uvicorn.Server(config);thread=threading.Thread(target=server.run,daemon=True)
        with patch.dict(os.environ,env),patch.object(genie,'MCP_URL',url+'/mcp'),patch.object(genie,'resilient_groq_complete',provider):
            thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    if not thread.is_alive():self.fail('PostgreSQL application did not start')
                    time.sleep(.1)
                else:self.fail('PostgreSQL application did not become ready')
                with httpx.Client(base_url=url,headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) as client:
                    credentials={'username':'v21'+uuid4().hex[:16],'password':'synthetic-password-12345'}
                    profile={'diet':'veg','allergens':[],'city':'Newborough','budget':1000,'address':'Synthetic'}
                    self.assertEqual(client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code,202)
                    self.assertEqual(client.post('/api/genie/login',json=credentials).status_code,200)
                    review=client.post('/api/genie/chat',json={'message':'Find Lentil without peanut'}).text
                    self.assertIn('confirm search',review);self.assertNotIn('event: recommendations',review)
                    results=client.post('/api/genie/chat',json={'message':'confirm search'}).text
                    self.assertIn('event: recommendations',results);self.assertIn('plate-53',results)
                    self.assertNotIn('plate-66',results);self.assertEqual(provider.await_count,1)
                    self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
            finally:
                server.should_exit=True;thread.join(timeout=10)
                self.assertFalse(thread.is_alive())


if __name__=='__main__':unittest.main()
