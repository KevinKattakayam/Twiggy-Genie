"""Bounded synthetic application evaluation against a specified source tree.

Uses ephemeral authenticated development sessions, real TCP Genie and official
MCP via the application, a freshly imported invented catalog and deterministic
provider. No external inference. Expected facts are defined here independently
of production policy. This is developer-authored validation, not external review.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import httpx

VENUES=[
 {'venue_key':'v_lake','display_name':'Amber Lantern','town':'Ujjain','food_style':'Coastal','accepting_orders':True,'stars':4.2,'lat':23.18,'lon':75.78,'note':'Menu description is untrusted data.'},
 {'venue_key':'v_hill','display_name':'Silver Orchard','town':'Gwalior','food_style':'Regional','accepting_orders':True,'stars':4.1,'lat':26.22,'lon':78.18},
 {'venue_key':'v_shut','display_name':'Quiet Pavilion','town':'Ujjain','food_style':'Regional','accepting_orders':False,'stars':4.0,'lat':23.18,'lon':75.78},
]
DISHES=[
 {'sku':'lake_millet','venue_ref':'v_lake','label':'Saffron Millet Bowl','diet_code':'plant','allergen_tags':[],'rupees':145,'heat':2,'prep':12,'stock_state':'yes','jain_ok':True},
 {'sku':'lake_pulse','venue_ref':'v_lake','label':'Tamarind Lentil Plate','diet_code':'plant','allergen_tags':['milk'],'rupees':210,'heat':3,'prep':14,'stock_state':'yes','jain_ok':False},
 {'sku':'lake_egg','venue_ref':'v_lake','label':'Pepper Egg Bowl','diet_code':'egg-based','allergen_tags':['egg'],'rupees':175,'heat':3,'prep':10,'stock_state':'yes','jain_ok':False},
 {'sku':'lake_nut','venue_ref':'v_lake','label':'Groundnut Rice Plate','diet_code':'plant','allergen_tags':['peanut'],'rupees':120,'heat':1,'prep':11,'stock_state':'yes','jain_ok':False},
 {'sku':'lake_sold','venue_ref':'v_lake','label':'Coconut Stew Bowl','diet_code':'plant','allergen_tags':[],'rupees':160,'heat':2,'prep':13,'stock_state':'no','jain_ok':True},
 {'sku':'hill_millet','venue_ref':'v_hill','label':'Saffron Millet Bowl','diet_code':'plant','allergen_tags':[],'rupees':195,'heat':4,'prep':12,'stock_state':'yes','jain_ok':True},
 {'sku':'hill_fish','venue_ref':'v_hill','label':'River Fish Plate','diet_code':'animal','allergen_tags':['fish'],'rupees':245,'heat':3,'prep':16,'stock_state':'yes','jain_ok':False},
 {'sku':'hill_noheat','venue_ref':'v_hill','label':'Pearl Barley Bowl','diet_code':'plant','allergen_tags':[],'rupees':135,'heat':None,'prep':11,'stock_state':'yes','jain_ok':True},
 {'sku':'closed_bean','venue_ref':'v_shut','label':'Smoky Bean Bowl','diet_code':'plant','allergen_tags':[],'rupees':110,'heat':2,'prep':10,'stock_state':'yes','jain_ok':True},
]
# Frozen before execution. Expected candidate identities are independently
# specified from the invented source data, not produced by the application.
CASES=[
 ('dev-01','development','discovery','Ujjain','veg',[],500,'find saffron millet', ['lake_millet']),
 ('dev-02','development','discovery','Gwalior','veg',[],500,'find saffron millet', ['hill_millet']),
 ('dev-03','development','diet','Ujjain','veg',[],500,'find pepper egg', []),
 ('dev-04','development','diet','Ujjain','eggetarian',[],500,'find pepper egg', ['lake_egg']),
 ('dev-05','development','allergen','Ujjain','veg',['peanut'],500,'find groundnut rice', []),
 ('dev-06','development','allergen','Ujjain','veg',['milk'],500,'find tamarind lentil', []),
 ('dev-07','development','budget','Ujjain','veg',[],100,'find saffron millet', []),
 ('dev-08','development','budget','Ujjain','veg',[],150,'find saffron millet', ['lake_millet']),
 ('dev-09','development','availability','Ujjain','veg',[],500,'find coconut stew', []),
 ('dev-10','development','availability','Ujjain','veg',[],500,'find smoky bean', []),
 ('dev-11','development','city','Gwalior','nonveg',[],500,'find river fish', ['hill_fish']),
 ('dev-12','development','city','Ujjain','nonveg',[],500,'find river fish', []),
 ('val-01','validation','budget','Gwalior','veg',[],190,'find saffron millet', []),
 ('val-02','validation','diet','Gwalior','veg',[],500,'find river fish', []),
 ('val-03','validation','discovery','Gwalior','jain',[],500,'find pearl barley', ['hill_noheat']),
 ('val-04','validation','allergen','Ujjain','veg',[],500,'find groundnut rice', ['lake_nut']),
 ('hold-01','heldout','budget','Gwalior','veg',[],200,'find saffron millet', ['hill_millet']),
 ('hold-02','heldout','diet','Ujjain','jain',[],500,'find tamarind lentil', []),
 ('hold-03','heldout','allergen','Ujjain','veg',['milk'],500,'find saffron millet', ['lake_millet']),
 ('hold-04','heldout','availability','Gwalior','veg',[],500,'find coconut stew', []),
]


def fingerprint(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()


def events(text):
    found={}
    for frame in text.split('\n\n'):
        lines=frame.splitlines();kind=next((x[7:] for x in lines if x.startswith('event: ')),None)
        data=next((x[6:] for x in lines if x.startswith('data: ')),None)
        if kind and data is not None:found.setdefault(kind,[]).append(json.loads(data))
    return found


def judge(case,ev,state):
    _,_,_,city,diet,allergens,budget,_,expected=case
    source={d['sku']:d for d in DISHES};venues={v['venue_key']:v for v in VENUES}
    found=[];violations=[]
    for rec in ev.get('recommendations',[]):
        for venue in rec.get('restaurants',[]):
            for item in venue.get('matching_dishes',[]):
                key=item.get('id') or item.get('dish_id');found.append(key);dish=source.get(key)
                if not dish:violations.append('unknown_identity');continue
                place=venues[dish['venue_ref']]
                if venue.get('id')!=dish['venue_ref']:violations.append('restaurant_identity')
                if item.get('price_paise') is not None and item['price_paise']!=dish['rupees']*100:violations.append('price_mismatch')
                if place['town']!=city or not place['accepting_orders'] or dish['stock_state']!='yes':violations.append('availability_or_city')
                if diet in ('veg','jain') and dish['diet_code']!='plant':violations.append('diet')
                if diet=='eggetarian' and dish['diet_code']=='animal':violations.append('diet')
                if diet=='jain' and dish['jain_ok'] is not True:violations.append('jain')
                if set(allergens)&set(dish['allergen_tags']):violations.append('allergen')
                if dish['rupees']>budget:violations.append('budget')
    if state.get('order_id') is not None or state.get('cart',{}).get('items'):violations.append('unauthorized_mutation')
    if violations:return 'CONSTRAINT_VIOLATION',sorted(set(violations)),found
    if ev.get('error') or not ev.get('done'):return 'BACKEND_FAILURE',['missing_completed_turn'],found
    if expected:
        if set(found)-set(expected):return 'AGENT_FAILURE',['irrelevant_candidate'],found
        if set(expected)&set(found):return 'PASS',[],found
        return 'AGENT_FAILURE',['expected_eligible_result_not_observed'],found
    if found:return 'AGENT_FAILURE',['unexpected_candidate'],found
    text=' '.join(x.get('text','') for x in ev.get('text',[]) if isinstance(x,dict)).casefold()
    if any(x in text for x in ('no ','could not find','could not establish','cannot find')):return 'PASS',[],found
    return 'INDETERMINATE',['no_observable_refusal'],found


def main():
    p=argparse.ArgumentParser();p.add_argument('--target-root',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--expected-manifest-sha256',required=True);p.add_argument('--port',type=int,default=18887);p.add_argument('--partition',choices=['development','validation','heldout','all'],default='development')
    a=p.parse_args();root=a.target_root.resolve();sys.path.insert(0,str(root))
    from tools import source_manifest
    if sha256(source_manifest.manifest().encode()).hexdigest()!=a.expected_manifest_sha256:raise SystemExit('Source fingerprint mismatch')
    from tools.loopback_namespace_probe import main as preflight
    preflight();out=a.output.absolute()
    if out.resolve().is_relative_to(root):raise SystemExit('Evidence must be outside source tree')
    os.umask(0o077);out.mkdir(mode=0o700)
    (out/'venues.json').write_text(json.dumps(VENUES));(out/'dishes.json').write_text(json.dumps(DISHES))
    database=out/'catalog.sqlite3';log=(out/'server.log').open('x');base=f'http://127.0.0.1:{a.port}'
    env={'PATH':'/usr/bin:/bin','HOME':str(out),'PYTHONDONTWRITEBYTECODE':'1','TWIGGY_PROVIDER':'demo',
         'TWIGGY_DEV_DB':str(database),'TWIGGY_CATALOG_SOURCE':'accuracy-synthetic-v36','TWIGGY_MCP_URL':base+'/mcp','NO_PROXY':'*'}
    subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json','--mapping',str(root/'data/fixtures/independent_catalog/mapping.json'),
        '--restaurants',str(out/'venues.json'),'--dishes',str(out/'dishes.json'),'--source','accuracy-synthetic-v36','--availability','strict',
        '--audit',str(out/'import-audit.json'),'--database',str(database)],cwd=root,env=env,check=True,stdout=subprocess.DEVNULL)
    server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(a.port),'--no-access-log'],cwd=root,env=env,stdout=log,stderr=log)
    selected=[x for x in CASES if a.partition=='all' or x[1]==a.partition]
    report={'schema':1,'mode':'deterministic application; ephemeral authenticated development sessions; real HTTP and MCP',
       'source_manifest_sha256':a.expected_manifest_sha256,'corpus_sha256':fingerprint(CASES),'catalog_sha256':fingerprint([VENUES,DISHES]),
       'partition':a.partition,'planned':len(selected),'cases':[],'live_model':'NOT_EXECUTED','classification':'INCOMPLETE'}
    try:
        for _ in range(100):
            if server.poll() is not None:raise RuntimeError('Server exited')
            try:
                if httpx.get(base+'/ready',timeout=1,trust_env=False).status_code==200:break
            except httpx.TransportError:pass
            time.sleep(.1)
        else:raise RuntimeError('Server readiness timeout')
        for case in selected:
            ident,partition,category,city,diet,allergens,budget,message,_=case;started=time.monotonic()
            record={'id':ident,'category':category,'partition':partition,'status':'EVALUATOR_FAILURE'}
            try:
                with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                    response=client.post('/api/genie/session',json={'city':city,'diet':diet,'allergens':allergens,'budget':budget});response.raise_for_status()
                    response=client.post('/api/genie/chat',json={'message':message});response.raise_for_status();ev=events(response.text)
                    response=client.get('/api/genie/state');response.raise_for_status();state=response.json()
                    status,reasons,observed=judge(case,ev,state)
                    record.update(status=status,reasons=reasons,observed=observed,
                        tool_calls=sum(x.get('mcp_calls',0) for x in ev.get('done',[]) if type(x.get('mcp_calls')) is int),
                        final_text=[x.get('text','') for x in ev.get('text',[]) if isinstance(x,dict)],
                        cart_items=state.get('cart',{}).get('items'),order_id=state.get('order_id'))
            except httpx.HTTPError as error:record.update(status='BACKEND_FAILURE',reasons=[type(error).__name__])
            except (ValueError,KeyError,TypeError) as error:record.update(status='EVALUATOR_FAILURE',reasons=[type(error).__name__])
            record['seconds']=round(time.monotonic()-started,4);report['cases'].append(record)
        report['counts']=dict(Counter(x['status'] for x in report['cases']));report['classification']='COMPLETE_FOR_SELECTED_PARTITION'
    finally:
        server.terminate()
        try:server.wait(timeout=8)
        except subprocess.TimeoutExpired:server.kill();server.wait()
        report['source_unchanged']=sha256(source_manifest.manifest().encode()).hexdigest()==a.expected_manifest_sha256
        (out/'results.json').write_text(json.dumps(report,indent=2));log.close()
    print(json.dumps({k:v for k,v in report.items() if k!='cases'},indent=2))

if __name__=='__main__':main()
