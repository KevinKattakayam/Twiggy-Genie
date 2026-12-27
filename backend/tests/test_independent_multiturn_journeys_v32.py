"""Independent scripted journeys through the existing connected evaluator.

These are synthetic customer scripts, not organizer scenarios or scores.
"""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from evals.organizer_journeys import run_case

ROOT=Path(__file__).resolve().parents[2]


class IndependentJourneys(unittest.TestCase):
    def test_twenty_five_scripted_multiturn_journeys(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=root/'catalog.sqlite3'
            subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json',
                '--mapping','data/fixtures/independent_catalog/mapping.json',
                '--restaurants','data/fixtures/independent_catalog/restaurants.json',
                '--dishes','data/fixtures/independent_catalog/dishes.json',
                '--source','independent-synthetic-v1','--availability','strict',
                '--database',str(db),'--audit',str(root/'audit.json')],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
            base=f'http://127.0.0.1:{port}'
            env={**os.environ,'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_PROVIDER':'demo','TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'127.0.0.1,localhost'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
                '--port',str(port),'--no-access-log'],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                with httpx.Client(timeout=1,trust_env=False) as client:
                    for _ in range(100):
                        if process.poll() is not None:self.fail('Synthetic server exited')
                        try:
                            if client.get(base+'/ready').status_code==200:break
                        except httpx.HTTPError:pass
                        time.sleep(.1)
                    else:self.fail('Synthetic server unavailable')
                name='Golden Lentil Millet'; dish='ck-103'; price=19000
                source={dish:{'name':name,'veg_type':'veg','jain_friendly':True,'allergens':[],'price':190}}
                for mode in range(5):
                    for n in range(1,6):
                        with self.subTest(mode=mode,quantity=n):
                            initial=n+1 if mode==1 else n
                            phrase=(f'remove one portion of {name}' if mode==1 else
                                    f'ek aur {name}' if mode==2 else f'make {name} to {n+1}')
                            expected=n if mode==1 else n+1
                            before={'items':{},'total_paise':0}
                            added={'items':{dish:initial},'total_paise':initial*price}
                            cart={'items':{dish:expected},'total_paise':expected*price}
                            edit={'action':'cart_edit','operation':'add','dish_id':dish,'quantity':initial,
                                  'evidence':name,'before':before,'after':added}
                            steps=[edit,{'action':'test_turn','message':phrase}]
                            if mode>=3:steps += [{'action':'preview'},{'action':'approve'},{'action':'track'}]
                            if mode==4:steps += [{'action':'cancel'}]
                            case={'id':mode*5+n,'text':f'find {name}',
                                  'profile':{'city':'Mysuru','diet':'veg','allergens':['peanut'],'budget':5000},
                                  'expect':{'diet_ok':True,'no_allergen':'peanut'},
                                  '_scenario_origin':'independent_synthetic','_independent_customer_script':[phrase]}
                            plan={'steps':steps,'completion':'order' if mode>=3 else 'cart','expected':cart}
                            result=run_case(base,str(db),case,source,'demo',plan)
                            self.assertEqual(result['scenario_origin'],'independent_synthetic')
                            self.assertEqual(len(result['turns']),2,result.get('reasons'))
                            self.assertEqual(result['status'],'success',result.get('reasons'))
                            self.assertEqual(result['orders_observed'],1 if mode>=3 else 0)
            finally:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()

if __name__=='__main__':unittest.main()
