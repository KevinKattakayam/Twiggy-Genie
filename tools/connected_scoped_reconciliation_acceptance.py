"""Prepared bounded HTTP/MCP/SQLite acceptance; requires isolated loopback.

Synthetic inputs only. This runner has not itself established acceptance until
it executes successfully in the independently verified operator environment.
"""
import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import httpx
from tools import source_manifest
from tools.connected_flagship_acceptance import sdk_retry

ROOT=Path(__file__).resolve().parents[1]


def synthetic_inputs():
    venues=[{'venue_key':'venue','display_name':'Invented Garden','town':'Mysuru',
             'food_style':'Invented','accepting_orders':True,'stars':4.5,'lat':12.2958,'lon':76.6394}]
    values=[('locked',100,True,[]),('old',230,False,['milk']),('unaffected',110,True,[]),
            ('replacement',120,True,[]),('economy',90,True,[])]
    dishes=[{'sku':key,'venue_ref':'venue','label':'Invented '+key,'diet_code':'plant',
             'allergen_tags':allergens,'rupees':price,'heat':2,'prep':10,'stock_state':'yes','jain_ok':jain}
            for key,price,jain,allergens in values]
    return venues,dishes


def assert_basket(assignment,items,*,preserve_unaffected=True):
    """Independent expectations for the synthetic customer and scoped change."""
    _,dishes=synthetic_inputs(); by_id={d['sku']:d for d in dishes}
    assert set(assignment)=={'first','second','third'}
    assert assignment['first']=='locked'
    assert assignment['third'] in ({'unaffected'} if preserve_unaffected else {'unaffected','replacement','economy'})
    assert assignment['second'] in {'replacement','economy'}
    counts={}
    for dish in assignment.values(): counts[dish]=counts.get(dish,0)+1
    assert counts==items
    assert sum(by_id[d]['rupees']*q for d,q in counts.items())<=350
    assert by_id[assignment['second']]['jain_ok'] is True
    assert all(not {'peanut','milk'}.intersection(by_id[d]['allergen_tags']) for d in counts)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--port',type=int,default=18887)
    parser.add_argument('--expected-manifest-sha256',required=True)
    args=parser.parse_args()
    if not 1024<=args.port<=65535: parser.error('Use an unprivileged port.')
    source_hash=sha256(source_manifest.manifest().encode()).hexdigest()
    if source_hash!=args.expected_manifest_sha256: parser.error('Source fingerprint does not match.')
    from tools.loopback_namespace_probe import main as preflight
    preflight()
    output=args.output.absolute()
    if output.resolve().is_relative_to(ROOT): parser.error('Output must be outside the source tree.')
    os.umask(0o077); output.mkdir(mode=0o700)
    venues,dishes=synthetic_inputs()
    (output/'venues.json').write_text(json.dumps(venues)); (output/'dishes.json').write_text(json.dumps(dishes))
    db=output/'catalog.sqlite3'; log=open(output/'server.log','x'); server=None
    env={'PATH':'/usr/bin:/bin','HOME':str(output),'TWIGGY_PROVIDER':'demo','TWIGGY_DEV_DB':str(db),
         'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1','TWIGGY_MCP_URL':f'http://127.0.0.1:{args.port}/mcp',
         'NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1'}
    subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json','--mapping',
        str(ROOT/'data/fixtures/independent_catalog/mapping.json'),'--restaurants',str(output/'venues.json'),
        '--dishes',str(output/'dishes.json'),'--source','independent-synthetic-v1','--availability','strict',
        '--audit',str(output/'import-audit.json'),'--database',str(db)],cwd=ROOT,env=env,check=True,stdout=subprocess.DEVNULL)
    base=f'http://127.0.0.1:{args.port}'; started=time.monotonic()
    report={'classification':'bounded connected HTTP/MCP/SQLite; synthetic catalog; demo provider',
            'source_manifest_sha256':source_hash,'status':'FAIL','checks':[],
            'not_covered':['parallel concurrent mutations','unknown catalog facts and no-replacement variants',
                           'browser acceptance','graph selective invalidation']}
    def start():
        process=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
            '--port',str(args.port),'--no-access-log'],cwd=ROOT,env=env,stdout=log,stderr=log)
        for _ in range(100):
            if process.poll() is not None: raise RuntimeError('Server exited before readiness.')
            try:
                if httpx.get(base+'/ready',timeout=1,trust_env=False).status_code==200: return process
            except httpx.TransportError: pass
            time.sleep(.1)
        process.terminate(); process.wait(timeout=8); raise RuntimeError('Server readiness timeout.')
    def stop(process):
        process.terminate()
        try: process.wait(timeout=8)
        except subprocess.TimeoutExpired: process.kill(); process.wait()
    def state(uid):
        with closing(sqlite3.connect(db)) as conn:
            allocation=conn.execute('SELECT assignment FROM meal_allocations WHERE user_id=?',(uid,)).fetchone()
            return {'assignment':json.loads(allocation[0]) if allocation else None,
                    'items':dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,))),
                    'orders':conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]}
    def post(client,route,body=None):
        response=client.post('/api/genie/'+route,json=body or {}); response.raise_for_status(); return response.json()
    def initialize_one(client):
        edits=[('add_slot',{'quantity':1}),('select',{'dish_id':'locked'}),('lock',{})]
        for revision,(operation,extra) in enumerate(edits):
            post(client,'meal-intent',{'expected_revision':revision,'operation':operation,'slot_id':'first',**extra})
        review=post(client,'proposals',{'kind':'meal_allocation','meal_revision':3,'expected_cart_version':3,
                                      'meal_assignment':{'first':'locked'}})
        assert review['status']=='FEASIBLE'
        assert post(client,'proposals/apply',{'proposal_id':review['proposals'][0]['proposal_id']})['status']=='OK'
    def accepted_quantities(uid):
        with closing(sqlite3.connect(db)) as conn:
            return json.loads(conn.execute('SELECT accepted_quantities FROM meal_allocations WHERE user_id=?',(uid,)).fetchone()[0])
    def quantity_and_lock_variants():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn: uid=conn.execute('SELECT max(id) FROM users').fetchone()[0]
            initialize_one(client)
            for revision,version,requested,old in ((3,4,2,1),(4,6,1,2)):
                change={'expected_revision':revision,'expected_cart_version':version,'operations':[{'expected_revision':revision,
                        'operation':'set_quantity','slot_id':'first','quantity':requested}]}
                reviewed=post(client,'meal-intent/review/batch',change)
                impact=reviewed['after']['impact']['assignments'][0]
                assert (impact['accepted_quantity'],impact['quantity'])==(old,requested)
                assert state(uid)['items']=={'locked':old} and accepted_quantities(uid)=={'first':old}
                assert post(client,'meal-intent/review/apply',{'review_id':reviewed['review_id']})['status']=='OK'
                assert state(uid)['items']=={'locked':old} and accepted_quantities(uid)=={'first':old}
                assert post(client,'preview')['status']=='REJECTED'
                repair=post(client,'proposals',{'kind':'meal_repair','meal_revision':revision+1,
                    'expected_cart_version':version+1,'meal_candidates':{'first':['locked']}})
                assert repair['status']=='FEASIBLE' and repair['proposals'][0]['review']['verification']['status']=='VERIFIED'
                assert post(client,'proposals/apply',{'proposal_id':repair['proposals'][0]['proposal_id']})['status']=='OK'
                assert state(uid)['items']=={'locked':requested} and accepted_quantities(uid)=={'first':requested}
            assert state(uid)['orders']==0
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn: uid=conn.execute('SELECT max(id) FROM users').fetchone()[0]
            initialize_one(client)
            change={'expected_revision':3,'expected_cart_version':4,'operations':[{'expected_revision':3,
                    'operation':'set_requirements','slot_id':'first','requirements':{'budget_paise':9000}}]}
            review=post(client,'meal-intent/review/batch',change); assert review['after']['impact']['status']=='LOCKED_CONFLICT'
            assert post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            conflict=post(client,'proposals',{'kind':'meal_repair','meal_revision':4,'expected_cart_version':5,
                                              'meal_candidates':{'first':['locked','economy']}})
            assert conflict['status']=='NEEDS_USER_DECISION' and conflict['reason']=='locked_selection_conflict'
            assert state(uid)['items']=={'locked':1} and post(client,'preview')['status']=='REJECTED'
            unlock={'expected_revision':4,'expected_cart_version':5,'operations':[{'expected_revision':4,
                    'operation':'unlock','slot_id':'first'}]}
            review=post(client,'meal-intent/review/batch',unlock)
            assert state(uid)['items']=={'locked':1}
            assert post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            repair=post(client,'proposals',{'kind':'meal_repair','meal_revision':5,'expected_cart_version':6,
                                           'meal_candidates':{'first':['locked','economy']}})
            assert repair['status']=='FEASIBLE' and repair['proposals'][0]['review']['items']=={'economy':1}
            assert post(client,'proposals/apply',{'proposal_id':repair['proposals'][0]['proposal_id']})['status']=='OK'
            assert state(uid)['items']=={'economy':1} and state(uid)['orders']==0
        report['checks'] += ['quantity_increase_and_decrease','accepted_quantities_preserved_until_repair',
                             'locked_conflict_reviewed_unlock_and_verified_replacement']
    def interleaved_revision_variant():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as a, \
             httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as b:
            credentials={'username':'synthetic_scoped_race','password':'synthetic-test-password'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
            assert a.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
            assert post(a,'login',credentials)['status']=='OK' and post(b,'login',credentials)['status']=='OK'
            with closing(sqlite3.connect(db)) as conn:
                uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
            initialize_one(a)
            stale_repair=post(a,'proposals',{'kind':'meal_repair','meal_revision':3,'expected_cart_version':4,
                                             'meal_candidates':{'first':['locked']}})['proposals'][0]['proposal_id']
            def qty(value):
                return {'expected_revision':3,'expected_cart_version':4,'operations':[{'expected_revision':3,
                        'operation':'set_quantity','slot_id':'first','quantity':value}]}
            first=post(a,'meal-intent/review/batch',qty(2)); second=post(b,'meal-intent/review/batch',qty(3))
            assert post(b,'meal-intent/review/apply',{'review_id':second['review_id']})['status']=='OK'
            assert post(a,'meal-intent/review/apply',{'review_id':first['review_id']})['status']=='REJECTED'
            assert post(a,'proposals/apply',{'proposal_id':stale_repair})['status']=='REJECTED'
            assert state(uid)['items']=={'locked':1} and accepted_quantities(uid)=={'first':1}
            with closing(sqlite3.connect(db)) as conn:
                revision,payload=conn.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
            assert revision==4 and json.loads(payload)['slots'][0]['quantity']==3
        report['checks'] += ['interleaved_sessions_reject_stale_requirement_and_repair']
    try:
        server=start()
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client, \
             httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as stranger:
            login={'username':'synthetic_scoped_owner','password':'synthetic-test-password'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
            signup=client.post('/api/genie/signup',json={**login,'profile':profile}); assert signup.status_code==202
            assert post(client,'login',login)['status']=='OK'
            post(stranger,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn:
                uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(login['username'],)).fetchone()[0]
            edits=[('add_slot','first',{'quantity':1}),('select','first',{'dish_id':'locked'}),
                   ('lock','first',{}),('add_slot','second',{'quantity':1}),('add_slot','third',{'quantity':1})]
            for rev,(operation,slot,extra) in enumerate(edits):
                post(client,'meal-intent',{'expected_revision':rev,'operation':operation,'slot_id':slot,**extra})
            initial=post(client,'proposals',{'kind':'meal_allocation','meal_revision':5,'expected_cart_version':5,
                'meal_assignment':{'first':'locked','second':'old','third':'unaffected'}})
            assert initial['status']=='FEASIBLE' and initial['proposals']
            assert post(client,'proposals/apply',{'proposal_id':initial['proposals'][0]['proposal_id']})['status']=='OK'
            original=state(uid); assert original['items']=={'locked':1,'old':1,'unaffected':1}
            old_preview=post(client,'preview'); assert old_preview['status']=='OK'
            change={'expected_revision':5,'expected_cart_version':6,'budget_paise':35000,'request_allergens':['milk'],
                    'operations':[{'expected_revision':5,'operation':'set_requirements','slot_id':'second','requirements':{'diet':'jain'}}]}
            review=post(client,'meal-intent/review/batch',change)
            assert review['after']['impact']['status']=='REQUIRES_RECONCILIATION' and state(uid)==original
            assert post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            assert state(uid)==original
            assert post(client,'approve',{'stage':'order','review_id':old_preview['preview']['review_id']})['status']=='REJECTED'
            repair=post(client,'proposals',{'kind':'meal_repair','meal_revision':6,'expected_cart_version':7,
                'meal_candidates':{'first':['locked'],'second':['old','replacement','economy'],
                                   'third':['unaffected','replacement','economy']}})
            assert repair['status']=='FEASIBLE' and len(repair['proposals'])>=2
            assert len({tuple(sorted(p['review']['meal_assignment'].items())) for p in repair['proposals']})==len(repair['proposals'])
            for option in repair['proposals']:
                assert option['review']['verification']['status']=='VERIFIED'
                assert_basket(option['review']['meal_assignment'],option['review']['items'],preserve_unaffected=False)
            candidate=next(p for p in repair['proposals'] if p['review']['meal_assignment']['third']=='unaffected')
            stale_alternative=next(p for p in repair['proposals'] if p['proposal_id']!=candidate['proposal_id'])
            assert candidate['review']['verification']['status']=='VERIFIED'
            assert_basket(candidate['review']['meal_assignment'],candidate['review']['items'])
            assert post(stranger,'proposals/apply',{'proposal_id':candidate['proposal_id']})['status']=='REJECTED'
            assert post(client,'proposals/apply',{'proposal_id':candidate['proposal_id']})['status']=='OK'
            assert post(client,'proposals/apply',{'proposal_id':candidate['proposal_id']})['status']=='REJECTED'
            assert post(client,'proposals/apply',{'proposal_id':stale_alternative['proposal_id']})['status']=='REJECTED'
            repaired=state(uid); assert_basket(repaired['assignment'],repaired['items']); assert repaired['orders']==0
            report['checks'] += ['reviewed_scoped_change','cart_preserved','stale_checkout_rejected',
                'locked_and_unaffected_preserved','multiple_verified_alternatives','selected_alternative_approved',
                'stale_alternative_cross_account_and_duplicate_denied']
            stop(server); server=None; server=start()
            assert post(client,'login',login)['status']=='OK'
            assert state(uid)==repaired
            current=client.get('/api/genie/meal-intent/allocation'); current.raise_for_status()
            assert current.json()['status']=='CONSISTENT'
            preview=post(client,'preview'); assert preview['status']=='OK'
            approval={'stage':'order','review_id':preview['preview']['review_id']}
            assert post(client,'approve',approval)['status']=='OK'
            assert post(client,'approve',approval)['status']=='REJECTED'
            assert state(uid)['orders']==1
            report['checks'] += ['restart_owner_recovery','fresh_separate_checkout','one_persisted_order']
        quantity_and_lock_variants(); interleaved_revision_variant()
        assert asyncio.run(sdk_retry(base)); report['checks'].append('eight_mcp_tools_and_idempotent_retry')
        report['status']='PARTIAL_PASS'
    finally:
        if server is not None: stop(server)
        log.close(); report['duration_seconds']=round(time.monotonic()-started,3)
        report['source_unchanged']=sha256(source_manifest.manifest().encode()).hexdigest()==source_hash
        if not report['source_unchanged']: report['status']='FAIL'
        (output/'result.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))


if __name__=='__main__': main()
