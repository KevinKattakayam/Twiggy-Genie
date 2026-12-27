"""Controlled weather drives actual customer recommendation output."""
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import httpx

ROOT=Path(__file__).resolve().parents[2]


class ContextHTTPTest(unittest.TestCase):
    def test_weather_ranking_explanation_and_consent_withdrawal(self):
        self._journey(live=False)

    @unittest.skipUnless(os.environ.get('TWIGGY_TEST_LIVE_WEATHER')=='1','Live synthetic-location weather requires explicit opt-in')
    def test_live_weather_context_and_recommendation(self):
        self._journey(live=True)

    def _journey(self, *, live):
        from evals.organizer_tasks import parse_events
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); database=str(root/'app.sqlite3'); bootstrap=root/'server.py'
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            weather_patch='' if live else '''from datetime import datetime,timedelta,timezone\nfrom backend import contextual_intelligence as c\nasync def fake(self,latitude,longitude):\n return c.WeatherEvidence("controlled-provider",datetime.now(timezone.utc)+timedelta(seconds=30),18.,1.,61)\nc.OpenMeteoWeather.current=fake\n'''
            bootstrap.write_text('import uvicorn\n'+weather_patch+'uvicorn.run("backend.app:app",host="127.0.0.1",port=%d,ws="none",access_log=False)\n'%port)
            env={**os.environ,'TWIGGY_DEV_DB':database,'TWIGGY_PROVIDER':'demo','TWIGGY_MCP_URL':base+'/mcp',
                 'TWIGGY_WEATHER_OPEN_METEO_ENABLED':'1','NO_PROXY':'127.0.0.1,localhost'}
            env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','')
            process=subprocess.Popen([sys.executable,str(bootstrap)],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},trust_env=False,timeout=20) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Application exited')
                        try:
                            if client.get('/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Application not ready')
                    from backend import catalog_revision
                    with sqlite3.connect(database) as db:
                        menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
                        restaurant=dict(menu[0]);restaurant.update(id='weather-test-venue',name='Fixture Venue',cuisine='Fixture Cuisine')
                        dish=dict(next(item for item in menu[0]['dishes'] if item['id']=='d4'))
                        dish.update(id='weather-test-dish');restaurant['dishes']=[dish];menu.append(restaurant)
                        db.execute('BEGIN IMMEDIATE');catalog_revision.replace_catalog(db,menu);db.commit()
                    self.assertEqual(client.post('/api/genie/session',json={'city':'Pune','diet':'veg','allergens':['milk'],'budget':1000}).status_code,200)
                    def search():
                        response=client.post('/api/genie/chat',json={'message':'show food'});response.raise_for_status()
                        return parse_events(response.text)['recommendations'][0]['grounded_evidence']['candidates']
                    initial=search()
                    ctx=client.post('/api/genie/context',json={'timezone_name':'UTC','weather_consent':True,
                        'latitude':0.,'longitude':0.,'ranking_rules':[{'trigger':'rain','cuisine':'Fixture Cuisine'}]})
                    self.assertEqual(ctx.status_code,200,ctx.text)
                    weather=ctx.json()['weather']
                    self.assertEqual((weather['status'],weather['source']),('FRESH','Open-Meteo' if live else 'controlled-provider'))
                    rainy=search()
                    from backend.contextual_ranking import RAIN_CODES
                    raining=weather['precipitation_mm']>0 and weather['weather_code'] in RAIN_CODES
                    if raining:
                        self.assertEqual(rainy[0]['candidate_id'],'weather-test-dish')
                        self.assertIn('provider-reported rain',rainy[0]['ranking_reason'])
                    else:
                        self.assertEqual([row['candidate_id'] for row in rainy],[row['candidate_id'] for row in initial])
                    if live:print('Live synthetic-location weather:',weather['status'],'rain rule active:',raining)
                    self.assertNotIn('d1',{row['candidate_id'] for row in rainy if row['status']=='VERIFIED'})
                    withdrawn=client.post('/api/genie/context',json={'timezone_name':'UTC'})
                    self.assertEqual(withdrawn.json()['weather']['status'],'NOT_ENABLED')
                    self.assertEqual([row['candidate_id'] for row in search()],[row['candidate_id'] for row in initial])
                    self.assertEqual(client.get('/api/genie/state').json()['cart']['items'],[])
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()


if __name__=='__main__':unittest.main()
