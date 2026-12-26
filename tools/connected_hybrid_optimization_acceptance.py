"""Prepared bounded HTTP/MCP/SQLite acceptance; requires isolated loopback.

Synthetic inputs only. This runner has not itself established acceptance until
it executes successfully in the independently verified operator environment.
"""
import argparse
import asyncio
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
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
    venues.append({'venue_key':'venue2','display_name':'Invented Grove','town':'Mysuru',
                   'food_style':'Invented','accepting_orders':True,'stars':4.5,'lat':12.2958,'lon':76.6394})
    values=[('locked',100,True,[]),('old',230,False,['milk']),('unaffected',110,True,[]),
            ('replacement',120,True,[]),('economy',90,True,[]),('unknown-facts',100,True,[]),('nonjain-cheap',100,False,[])]
    values += [(f'bounded-{i:02}',100+i,True,[]) for i in range(11)]
    dishes=[{'sku':key,'venue_ref':'venue','label':'Invented '+key,'diet_code':'plant',
             'allergen_tags':allergens,'rupees':price,'heat':2,'prep':10,'stock_state':'yes','jain_ok':jain}
            for key,price,jain,allergens in values]
    for dish in dishes:
        if dish['sku']=='bounded-00':dish['heat']=1
        if dish['sku'] in ('bounded-01','bounded-02'):dish['heat']=3
    for key,venue,price in [('interact-c','venue',150),('interact-e','venue2',130),('interact-f','venue2',240)]:
        dishes.append({'sku':key,'venue_ref':venue,'label':'Invented '+key,'diet_code':'plant',
                       'allergen_tags':[],'rupees':price,'heat':2,'prep':10,'stock_state':'yes','jain_ok':True})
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
    parser.add_argument('--spice-only',action='store_true',help='Run the dedicated spice-impact workflow and MCP check.')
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
            'not_covered':['parallel concurrent mutations',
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
            no_replacement=post(client,'proposals',{'kind':'meal_repair','meal_revision':5,'expected_cart_version':6,
                                                   'meal_candidates':{'first':['locked']}})
            assert no_replacement['status']=='INFEASIBLE' and no_replacement['search_complete']
            assert not no_replacement['proposals'] and state(uid)['items']=={'locked':1}
            diagnosis=no_replacement['diagnosis']
            assert diagnosis['status']=='SUBSET_MINIMAL_CONFLICT' and diagnosis['conflict']==['slot:first:budget_paise']
            assert not diagnosis['actionable'] and diagnosis['informational_counterfactuals']
            assert not diagnosis['informational_counterfactuals'][0]['actionable']
            assert post(client,'preview')['status']=='REJECTED'
            repair=post(client,'proposals',{'kind':'meal_repair','meal_revision':5,'expected_cart_version':6,
                                           'meal_candidates':{'first':['locked','economy']}})
            assert repair['status']=='FEASIBLE' and repair['proposals'][0]['review']['items']=={'economy':1}
            assert post(client,'proposals/apply',{'proposal_id':repair['proposals'][0]['proposal_id']})['status']=='OK'
            assert state(uid)['items']=={'economy':1} and state(uid)['orders']==0
        report['checks'] += ['quantity_increase_and_decrease','accepted_quantities_preserved_until_repair',
                             'locked_conflict_reviewed_unlock_and_verified_replacement','no_replacement_preserves_cart',
                             'scoped_budget_conflict_and_non_actionable_verified_counterfactual']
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
    def bounded_initial_allocation():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500})
            names=('first','second','third')
            for revision,name in enumerate(names):
                post(client,'meal-intent',{'expected_revision':revision,'operation':'add_slot','slot_id':name,'quantity':1})
            candidates=[f'bounded-{i:02}' for i in range(11)]
            result=post(client,'meal-intent/plan',{'expected_revision':3,'candidates':{name:candidates for name in names}})
            contract=result['solver_contract']
            assert result['status']=='FEASIBLE' and result['verification']['status']=='VERIFIED'
            assert contract['solver_mode']=='BOUNDED_BEST_FIRST'
            assert contract['declared_search_space']==1331 and not contract['search_complete']
            assert contract['termination_reason'] in {'SEARCH_BUDGET_REACHED','NODE_BUDGET_REACHED','FRONTIER_BUDGET_REACHED'}
            assert contract['explored_combinations']<=contract['search_budget']
        report['checks'].append('bounded_best_first_initial_allocation_independently_verified')
    def bounded_reviewed_repair():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':1000})
            with closing(sqlite3.connect(db)) as conn: uid=conn.execute('SELECT max(id) FROM users').fetchone()[0]
            edits=[('add_slot','first',{'quantity':1}),('select','first',{'dish_id':'locked'}),('lock','first',{}),
                   ('add_slot','second',{'quantity':1}),('add_slot','third',{'quantity':1}),('add_slot','fourth',{'quantity':1})]
            for rev,(operation,slot,extra) in enumerate(edits):
                post(client,'meal-intent',{'expected_revision':rev,'operation':operation,'slot_id':slot,**extra})
            assignment={'first':'locked','second':'bounded-00','third':'bounded-00','fourth':'bounded-00'}
            initial=post(client,'proposals',{'kind':'meal_allocation','meal_revision':6,'expected_cart_version':6,'meal_assignment':assignment})
            assert initial['status']=='FEASIBLE'
            assert post(client,'proposals/apply',{'proposal_id':initial['proposals'][0]['proposal_id']})['status']=='OK'
            before=state(uid); assert before['items']=={'locked':1,'bounded-00':3}
            change={'expected_revision':6,'expected_cart_version':7,'operations':[{'expected_revision':6,
                    'operation':'set_quantity','slot_id':'second','quantity':2}]}
            review=post(client,'meal-intent/review/batch',change)
            assert state(uid)==before and post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            assert state(uid)==before
            candidates=[f'bounded-{i:02}' for i in range(11)]
            repair=post(client,'proposals',{'kind':'meal_repair','meal_revision':7,'expected_cart_version':8,
                'meal_candidates':{'first':['locked'],'second':candidates,'third':candidates,'fourth':candidates}})
            assert repair['status']=='FEASIBLE' and repair['proposals']
            option=repair['proposals'][0]; data=option['review']; contract=data['solver_contract']
            assert data['verification']['status']=='VERIFIED' and data['meal_assignment']['first']=='locked'
            assert contract['solver_mode']=='BOUNDED_BEST_FIRST' and contract['declared_search_space']==1331
            assert not contract['search_complete'] and contract['termination_reason'] in {'SEARCH_BUDGET_REACHED','NODE_BUDGET_REACHED','FRONTIER_BUDGET_REACHED'}
            assert state(uid)==before and post(client,'proposals/apply',{'proposal_id':option['proposal_id']})['status']=='OK'
            assert post(client,'proposals/apply',{'proposal_id':option['proposal_id']})['status']=='REJECTED'
            after=state(uid); assert after['items'].get('locked')==1 and sum(after['items'].values())==5
            assert accepted_quantities(uid)=={'first':1,'second':2,'third':1,'fourth':1} and after['orders']==0
        report['checks'].append('bounded_reviewed_repair_quantity_lock_and_duplicate')
    def unknown_catalog_variant():
        with closing(sqlite3.connect(db)) as conn, conn:
            catalog=json.loads(conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            target=next(d for venue in catalog for d in venue['dishes'] if d['id']=='unknown-facts')
            target['allergens']=None
            conn.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn: uid=conn.execute('SELECT max(id) FROM users').fetchone()[0]
            initialize_one(client); before=state(uid)
            post(client,'meal-intent',{'expected_revision':3,'operation':'add_slot','slot_id':'second','quantity':1})
            result=post(client,'meal-intent/plan',{'expected_revision':4,
                'candidates':{'first':['locked'],'second':['unknown-facts']}})
            assert result['status']=='UNKNOWN' and result['missing_evidence']
            assert state(uid)==before and post(client,'preview')['status']=='REJECTED'
        report['checks'].append('unknown_allergen_facts_do_not_authorize_or_prove_infeasibility')
    def interacting_constraint_variant():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            credentials={'username':'synthetic_counterfactual','password':'synthetic-test-password'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
            assert client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
            assert post(client,'login',credentials)['status']=='OK'
            with closing(sqlite3.connect(db)) as conn:
                uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
            post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            post(client,'meal-intent',{'expected_revision':1,'operation':'set_requirements','slot_id':'meal',
                                      'requirements':{'diet':'jain','budget_paise':11000}})
            result=post(client,'meal-intent/plan',{'expected_revision':2,
                'candidates':{'meal':['nonjain-cheap','replacement']}})
            diagnosis=result['diagnosis']
            assert result['status']=='INFEASIBLE' and diagnosis['status']=='SUBSET_MINIMAL_CONFLICT'
            assert set(diagnosis['conflict'])=={'slot:meal:diet','slot:meal:budget_paise'}
            assert not diagnosis['actionable'] and len(diagnosis['informational_counterfactuals'])==1
            witness=diagnosis['informational_counterfactuals'][0]
            assert witness['hypothetical_removed_constraint']=='slot:meal:budget_paise'
            assert witness['additional_for_witness_paise']==1000 and not witness['actionable']
            assert not state(uid)['items'] and state(uid)['orders']==0
            proposed=post(client,'meal-intent/counterfactual/review',{'expected_revision':2,
                'candidates':{'meal':['nonjain-cheap','replacement']},'slot_id':'meal'})
            assert proposed['witness']['sufficient_for_witness_paise']==12000 and not state(uid)['items']
            with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as stranger:
                post(stranger,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
                assert post(stranger,'meal-intent/review/apply',{'review_id':proposed['review_id']})['status']=='REJECTED'
            assert post(client,'meal-intent/review/decline',{'review_id':proposed['review_id']})['status']=='OK'
            assert not state(uid)['items']
            proposed=post(client,'meal-intent/counterfactual/review',{'expected_revision':2,
                'candidates':{'meal':['nonjain-cheap','replacement']},'slot_id':'meal'})
            with closing(sqlite3.connect(db)) as conn,conn:
                catalog=json.loads(conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                dish=next(d for restaurant in catalog for d in restaurant['dishes'] if d['id']=='replacement')
                original_price=dish['price_paise'];dish['price_paise']+=1
                conn.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            assert post(client,'meal-intent/review/apply',{'review_id':proposed['review_id']})['status']=='REJECTED'
            assert not state(uid)['items']
            with closing(sqlite3.connect(db)) as conn,conn:
                catalog=json.loads(conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                next(d for restaurant in catalog for d in restaurant['dishes'] if d['id']=='replacement')['price_paise']=original_price
                conn.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            proposed=post(client,'meal-intent/counterfactual/review',{'expected_revision':2,
                'candidates':{'meal':['nonjain-cheap','replacement']},'slot_id':'meal'})
            approval={'review_id':proposed['review_id']}
            assert post(client,'meal-intent/review/apply',approval)['status']=='OK'
            assert post(client,'meal-intent/review/apply',approval)['status']=='REJECTED'
            assert not state(uid)['items']
            fresh=post(client,'meal-intent/plan',{'expected_revision':3,'candidates':{'meal':['replacement']}})
            assert fresh['status']=='FEASIBLE' and fresh['verification']['status']=='VERIFIED'
            basket=post(client,'proposals',{'kind':'meal_allocation','meal_revision':3,'expected_cart_version':3,
                                           'meal_assignment':{'meal':'replacement'}})
            assert basket['status']=='FEASIBLE'
            assert post(client,'proposals/apply',{'proposal_id':basket['proposals'][0]['proposal_id']})['status']=='OK'
            assert state(uid)['items']=={'replacement':1} and state(uid)['orders']==0
            preview=post(client,'preview');assert preview['status']=='OK'
            final={'stage':'order','review_id':preview['preview']['review_id']}
            assert post(client,'approve',final)['status']=='OK'
            assert post(client,'approve',final)['status']=='REJECTED' and state(uid)['orders']==1
        report['checks'].extend(['interacting_slot_budget_and_diet_with_non_actionable_verified_witness',
            'reviewed_counterfactual_then_separate_basket_and_checkout','counterfactual_decline_cross_account_and_catalog_stale'])
    def shared_budget_variant():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            credentials={'username':'synthetic_shared_budget','password':'synthetic-test-password'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
            assert client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
            assert post(client,'login',credentials)['status']=='OK'
            with closing(sqlite3.connect(db)) as conn:
                uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
            post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            post(client,'meal-intent',{'expected_revision':1,'operation':'set_requirements','slot_id':'meal','requirements':{'diet':'jain'}})
            lower=post(client,'meal-intent/review/batch',{'expected_revision':2,'expected_cart_version':2,'operations':[],'budget_paise':9000})
            assert post(client,'meal-intent/review/apply',{'review_id':lower['review_id']})['status']=='OK'
            draft=post(client,'meal-intent/plan',{'expected_revision':3,'candidates':{'meal':['replacement']}})
            assert draft['status']=='INFEASIBLE' and draft['diagnosis']['conflict']==['order:budget_paise']
            review=post(client,'meal-intent/counterfactual/review',{'expected_revision':3,
                'candidates':{'meal':['replacement']},'slot_id':'order','scope':'order'})
            assert review['witness']['current_shared_budget_paise']==9000
            assert review['witness']['sufficient_for_witness_paise']==12000 and not state(uid)['items']
            assert post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            assert not state(uid)['items']
            fresh=post(client,'meal-intent/plan',{'expected_revision':4,'candidates':{'meal':['replacement']}})
            assert fresh['status']=='FEASIBLE' and fresh['verification']['status']=='VERIFIED'
            basket=post(client,'proposals',{'kind':'meal_allocation','meal_revision':4,'expected_cart_version':4,
                                           'meal_assignment':{'meal':'replacement'}})
            assert post(client,'proposals/apply',{'proposal_id':basket['proposals'][0]['proposal_id']})['status']=='OK'
            assert state(uid)['items']=={'replacement':1} and state(uid)['orders']==0
            preview=post(client,'preview');assert preview['status']=='OK'
            assert post(client,'approve',{'stage':'order','review_id':preview['preview']['review_id']})['status']=='OK'
            assert state(uid)['orders']==1
        report['checks'].append('shared_budget_diagnosis_review_basket_and_separate_checkout')
    def multiple_conflicts_variant():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500})
            for revision,(operation,slot,extra) in enumerate([
                    ('add_slot','first',{'quantity':1}),('set_requirements','first',{'requirements':{'budget_paise':9000}}),
                    ('add_slot','second',{'quantity':1}),('set_requirements','second',{'requirements':{'budget_paise':9000}})]):
                post(client,'meal-intent',{'expected_revision':revision,'operation':operation,'slot_id':slot,**extra})
            result=post(client,'meal-intent/plan',{'expected_revision':4,
                'candidates':{'first':['replacement'],'second':['replacement']}})
            diagnosis=result['diagnosis']
            assert result['status']=='INFEASIBLE' and diagnosis['conflict_enumeration_complete']
            assert {tuple(x) for x in diagnosis['minimal_conflicts']}=={('slot:first:budget_paise',),('slot:second:budget_paise',)}
            assert diagnosis['smallest_conflict_size_found']==1 and not diagnosis['minimum_cardinality_proven']
            assert not diagnosis['actionable'] and diagnosis['cache_hits']>0
        report['checks'].append('two_distinct_scoped_budget_conflicts_exhaustive_fixed_pool')
    def shared_scoped_interaction_variant():
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
            post(client,'session',{'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':1000})
            post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'first','quantity':1})
            post(client,'meal-intent',{'expected_revision':1,'operation':'set_requirements','slot_id':'first','requirements':{'budget_paise':14000}})
            post(client,'meal-intent',{'expected_revision':2,'operation':'add_slot','slot_id':'second','quantity':1})
            review=post(client,'meal-intent/review/batch',{'expected_revision':3,'expected_cart_version':3,'operations':[],'budget_paise':33000})
            assert post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            result=post(client,'meal-intent/plan',{'expected_revision':4,
                'candidates':{'first':['interact-c','interact-e'],'second':['interact-c','interact-f']}})
            diagnosis=result['diagnosis']
            assert result['status']=='INFEASIBLE' and set(diagnosis['conflict'])=={'slot:first:budget_paise','order:budget_paise'}
            assert {w['hypothetical_removed_constraint'] for w in diagnosis['informational_counterfactuals']}=={'slot:first:budget_paise','order:budget_paise'}
            assert all(not w['actionable'] for w in diagnosis['informational_counterfactuals'])
        report['checks'].append('interacting_shared_and_scoped_budget_fixed_pool')
    def spice_impact_variant():
        nonlocal server
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client, \
             httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as stranger:
            credentials={'username':'synthetic_spice_impact','password':'synthetic-test-password'}
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
            assert client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
            assert post(client,'login',credentials)['status']=='OK'
            post(stranger,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn:
                uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
            post(client,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
            before=state(uid)
            response=client.post('/api/genie/chat',json={'message':'make my meal spicy'});response.raise_for_status()
            frames=[frame.splitlines() for frame in response.text.split('\n\n') if frame.startswith('event: spice_impact\n')]
            assert len(frames)==1
            impact=json.loads(next(line[6:] for line in frames[0] if line.startswith('data: ')))
            assert impact['classification']=='DECISION_CHANGING' and impact['complete']
            counts=[x['verified_count'] for x in impact['outcomes']]
            assert len(counts)==5 and counts[0]>counts[2]>=1 and counts[3:]==[0,0] and state(uid)==before
            answer={'clarification_id':impact['clarification_id'],'minimum_spice':3}
            assert post(stranger,'meal-intent/spice-impact/answer',answer)['status']=='REJECTED'
            review=post(client,'meal-intent/spice-impact/answer',answer)
            assert review['status']=='REVIEW_REQUIRED' and state(uid)==before
            assert post(client,'meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            assert state(uid)==before
            fresh=post(client,'meal-intent/plan',{'expected_revision':2,'candidates':{'meal':['bounded-01']}})
            assert fresh['status']=='FEASIBLE' and fresh['verification']['status']=='VERIFIED'
            receipt=post(client,'meal-intent/receipt',{'expected_revision':2,'assignment':{'meal':'bounded-01'}})
            assert receipt['verification']['status']=='VERIFIED_AGAINST_CAPTURED_EVIDENCE'
            assert receipt['verification']['freshness']=='CURRENT' and receipt['verification']['authenticity']=='NOT_ESTABLISHED'
            duplicate=post(client,'meal-intent/receipt',{'expected_revision':2,'assignment':{'meal':'bounded-01'}})
            assert duplicate['receipt_id']==receipt['receipt_id']
            assert stranger.get('/api/genie/meal-intent/receipt/'+receipt['receipt_id']).status_code==404
            stop(server); server=None; server=start()
            # Process-local sessions and reviews do not survive restart; authenticate again.
            assert post(client,'login',credentials)['status']=='OK'
            post(stranger,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
            recovered=client.get('/api/genie/meal-intent/receipt/'+receipt['receipt_id']);recovered.raise_for_status()
            recovered=recovered.json()
            assert recovered['receipt_id']==receipt['receipt_id'] and recovered['receipt']['sha256']==receipt['receipt']['sha256']
            assert recovered['verification']['status']=='VERIFIED_AGAINST_CAPTURED_EVIDENCE' and recovered['verification']['freshness']=='CURRENT'
            assert stranger.get('/api/genie/meal-intent/receipt/'+receipt['receipt_id']).status_code==404
            duplicate=post(client,'meal-intent/receipt',{'expected_revision':2,'assignment':{'meal':'bounded-01'}})
            assert duplicate['receipt_id']==receipt['receipt_id'] and duplicate['receipt']['sha256']==receipt['receipt']['sha256']
            report['checks'].append('receipt_application_restart_authenticated_owner_recovery')
            basket=post(client,'proposals',{'kind':'meal_allocation','meal_revision':2,'expected_cart_version':2,
                                           'meal_assignment':{'meal':'bounded-01'}})
            with closing(sqlite3.connect(db)) as conn:
                before_catalog=conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            scenario=post(client,'meal-intent/repairability',{'expected_revision':2,
                'candidates':{'meal':['bounded-00','bounded-01','bounded-02']},'assignment':{'meal':'bounded-01'}})
            assert scenario['status']=='OK' and not scenario['actionable']
            assert scenario['scenarios'][0]['status']=='VERIFIED_REPAIR' and not state(uid)['items']
            comparison=post(client,'meal-intent/repairability/compare',{'expected_revision':2,
                'candidates':{'meal':['bounded-00','bounded-01','bounded-02']},
                'assignments':[{'meal':'bounded-01'},{'meal':'bounded-02'}],
                'scenarios':[{'type':'DISH_UNAVAILABLE','dish_id':'bounded-01'},
                             {'type':'DISH_PRICE_INCREASE','dish_id':'bounded-01','increase_paise':100},
                             {'type':'RESTAURANT_UNAVAILABLE','restaurant_id':'venue'}]})
            assert comparison['status']=='OK' and not comparison['actionable']
            assert comparison['ranking_status']=='INCOMPARABLE_OR_INCOMPLETE'
            assert comparison['baskets'][0]['scenarios'][0]['status']=='VERIFIED_REPAIR'
            assert comparison['baskets'][1]['scenarios'][0]['status']=='NO_REPAIR_NEEDED'
            assert comparison['baskets'][0]['scenarios'][1]['status']=='NO_REPAIR_NEEDED'
            assert all(b['scenarios'][2]['status']=='NO_VERIFIED_REPAIR' for b in comparison['baskets'])
            ranked=post(client,'meal-intent/repairability/compare',{'expected_revision':2,
                'candidates':{'meal':['bounded-00','bounded-01','bounded-02']},
                'assignments':[{'meal':'bounded-01'},{'meal':'bounded-02'}],
                'scenarios':[{'type':'RESTAURANT_UNAVAILABLE','restaurant_id':'venue'}]})
            assert ranked['ranking_status']=='PARETO_WITHIN_COMPARED_SET'
            assert ranked['baskets'][0]['nondominated_in_compared_set'] and not ranked['baskets'][1]['nondominated_in_compared_set']
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]==before_catalog
            assert post(client,'proposals/apply',{'proposal_id':basket['proposals'][0]['proposal_id']})['status']=='OK'
            preview=post(client,'preview');assert preview['status']=='OK'
            confirmation={'stage':'order','review_id':preview['preview']['review_id']}
            assert post(client,'approve',confirmation)['status']=='OK'
            assert post(client,'approve',confirmation)['status']=='REJECTED' and state(uid)['orders']==1
            recovered=client.get('/api/genie/meal-intent/receipt/'+receipt['receipt_id']);recovered.raise_for_status()
            assert recovered.json()['verification']['freshness']=='STALE'
            assert recovered.json()['verification']['status']=='VERIFIED_AGAINST_CAPTURED_EVIDENCE'
        report['checks'].extend(['spice_impact_answer_review_allocation_and_checkout','hypothetical_dish_loss_verified_without_mutation',
            'common_dish_price_restaurant_scenarios','unsigned_allocation_evidence_recomputed',
            'bounded_scenario_pareto_comparison','durable_owner_bound_receipt_stale_after_checkout'])
    def connected_mcp_checkout_race_and_loss():
        from contextlib import AsyncExitStack
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from backend import accounts
        gate=output/'checkout-gate';gate.mkdir(mode=0o700);loss=output/'checkout-loss';ports=(args.port+13,args.port+14);processes=[]
        def launch(port):
            isolated={**env,'TWIGGY_TEST_CHECKOUT_GATE':str(gate),'TWIGGY_TEST_CHECKOUT_LOSS':str(loss),
                      'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
            p=subprocess.Popen([sys.executable,'-m','uvicorn','tools.mcp_checkout_race_app_35:app','--host','127.0.0.1',
                '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log);processes.append(p)
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError('Checkout test server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:return p
                except httpx.TransportError:pass
                time.sleep(.1)
            raise RuntimeError('Checkout test server readiness timeout')
        try:
            first=launch(ports[0]);launch(ports[1]);hosts=[f'http://127.0.0.1:{port}' for port in ports]
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
            credentials={'username':'synthetic_checkout_race','password':'synthetic-test-password'}
            with httpx.Client(base_url=hosts[0],headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as a, \
                 httpx.Client(base_url=hosts[1],headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as b:
                assert a.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
                assert post(a,'login',credentials)['status']=='OK' and post(b,'login',credentials)['status']=='OK'
            # Two independently issued account tokens, never written to evidence.
            uid,token1,_=accounts.login(str(db),accounts.Credentials(**credentials))
            uid2,token2,_=accounts.login(str(db),accounts.Credentials(**credentials));assert uid==uid2 and token1!=token2
            async def race():
                async with AsyncExitStack() as stack:
                    sessions=[]
                    for token,host in zip((token1,token2),hosts):
                        http=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=30,trust_env=False))
                        read,write,_=await stack.enter_async_context(streamable_http_client(host+'/mcp',http_client=http))
                        session=await stack.enter_async_context(ClientSession(read,write));await session.initialize();sessions.append(session)
                    a,b=sessions
                    async def tool(client,name,params):
                        result=await client.call_tool(name,params);assert not result.isError;return result.structuredContent
                    assert (await tool(a,'add_to_cart',{'dish_id':'economy'}))['status']=='OK'
                    preview=await tool(a,'preview_order',{});confirmation=preview['data']['confirmation_id']
                    (gate/'armed').write_text('armed')
                    results=await asyncio.gather(tool(a,'place_order',{'confirmation_id':confirmation}),tool(b,'place_order',{'confirmation_id':confirmation}))
                    (gate/'armed').unlink()
                    assert len(list(gate.glob('arrived-*')))==2 and all(x['status']=='OK' for x in results)
                    assert results[0]['data']['order_id']==results[1]['data']['order_id']
                    assert sorted(bool(x['data']['retry']) for x in results)==[False,True]
                    return results[0]['data']['order_id']
            order=asyncio.run(race())
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]==1
                assert conn.execute('SELECT count(*) FROM cart_items WHERE user_id=?',(uid,)).fetchone()[0]==0
            report['checks'].append('two_process_official_mcp_duplicate_checkout_one_order')
            loss_credentials={'username':'synthetic_checkout_lost_mcp','password':'synthetic-test-password'}
            with httpx.Client(base_url=hosts[0],headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                assert client.post('/api/genie/signup',json={**loss_credentials,'profile':profile}).status_code==202
                assert post(client,'login',loss_credentials)['status']=='OK'
            loss_uid,loss_token,_=accounts.login(str(db),accounts.Credentials(**loss_credentials))
            async def lose():
                async with AsyncExitStack() as stack:
                    http=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+loss_token},timeout=30,trust_env=False))
                    read,write,_=await stack.enter_async_context(streamable_http_client(hosts[0]+'/mcp',http_client=http))
                    session=await stack.enter_async_context(ClientSession(read,write));await session.initialize()
                    added=await session.call_tool('add_to_cart',{'dish_id':'economy'});assert added.structuredContent['status']=='OK'
                    preview=await session.call_tool('preview_order',{});confirmation=preview.structuredContent['data']['confirmation_id']
                    loss.write_text('armed')
                    lost=await session.call_tool('place_order',{'confirmation_id':confirmation})
                    assert lost.isError and not loss.exists()
                    return confirmation
            confirmation=asyncio.run(lose())
            with closing(sqlite3.connect(db)) as conn:
                rows=conn.execute('SELECT id FROM orders WHERE user_id=?',(loss_uid,)).fetchall();assert len(rows)==1
                lost_order=rows[0][0]
            stop(first);processes.remove(first);first=launch(ports[0])
            async def recover_retry():
                async with AsyncExitStack() as stack:
                    http=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+loss_token},timeout=30,trust_env=False))
                    read,write,_=await stack.enter_async_context(streamable_http_client(hosts[0]+'/mcp',http_client=http))
                    session=await stack.enter_async_context(ClientSession(read,write));await session.initialize()
                    recovered=await session.call_tool('track_order',{'confirmation_id':confirmation})
                    assert recovered.structuredContent['data']['order_id']==lost_order
                    retried=await session.call_tool('place_order',{'confirmation_id':confirmation})
                    assert retried.structuredContent['data']['order_id']==lost_order and retried.structuredContent['data']['retry']
            asyncio.run(recover_retry())
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(loss_uid,)).fetchone()[0]==1
            report['checks'].append('official_mcp_postcommit_loss_restart_idempotent_retry')
            old='tcp duplicate checkout, counterfactual race and idempotent retry after response loss'
            if old in report['not_covered']:report['not_covered'].remove(old)
            report['not_covered'].append('counterfactual race')
        finally:
            for p in processes:stop(p)
    def direct_mcp_cart_lifecycle():
        from contextlib import AsyncExitStack
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        port=args.port+12
        isolated={**env,'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
        p=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
            '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log)
        try:
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError('Direct MCP server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:break
                except httpx.TransportError:pass
                time.sleep(.1)
            else:raise RuntimeError('Direct MCP server readiness timeout')
            async def exercise():
                async with httpx.AsyncClient(timeout=30,trust_env=False) as http:
                    tokens=[]
                    for _ in range(2):
                        issued=await http.post(base+'/api/eval/token',json={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500})
                        issued.raise_for_status();tokens.append(issued.json()['token'])
                async with AsyncExitStack() as stack:
                    sessions=[]
                    for token,host in ((tokens[0],base),(tokens[0],f'http://127.0.0.1:{port}'),(tokens[1],f'http://127.0.0.1:{port}')):
                        http=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=30,trust_env=False))
                        read,write,_=await stack.enter_async_context(streamable_http_client(host+'/mcp',http_client=http))
                        session=await stack.enter_async_context(ClientSession(read,write));await session.initialize();sessions.append(session)
                    a,b,other=sessions;op='direct_operation_test_0001';wf='direct_workflow_test_00001'
                    args={'dish_id':'economy','quantity':1,'operation':'add','expected_cart_version':0,'operation_id':op,'workflow_id':wf}
                    async def call(session,name,arguments):
                        result=await session.call_tool(name,arguments);assert not result.isError;return result.structuredContent
                    first=await call(a,'add_to_cart',args);assert first['status']=='OK' and not first['data']['operation']['replayed']
                    # A different process cannot bypass the still-unacknowledged fence.
                    blocked=await call(b,'add_to_cart',{**args,'operation_id':'different_direct_operation_01','expected_cart_version':1})
                    assert blocked['status']=='REJECTED'
                    duplicate=await call(b,'add_to_cart',args);assert duplicate['status']=='OK' and duplicate['data']['operation']['replayed']
                    conflict=await call(b,'add_to_cart',{**args,'quantity':2});assert conflict['status']=='REJECTED'
                    hidden=await call(other,'view_cart',{'operation_id':op,'reconcile':True});assert hidden['data']['status']=='UNKNOWN'
                    unrelated=await call(other,'add_to_cart',{'dish_id':'economy','quantity':1});assert unrelated['status']=='OK'
                    resolved=await call(b,'view_cart',{'operation_id':op,'reconcile':True});assert resolved['data']['status']=='COMMITTED'
                    fresh=await call(a,'add_to_cart',{**args,'operation_id':'different_direct_operation_01','expected_cart_version':1})
                    assert fresh['status']=='OK';await call(a,'view_cart',{'operation_id':'different_direct_operation_01','reconcile':True})
                    stale=await call(a,'add_to_cart',{**args,'operation_id':'stale_direct_operation_0001'})
                    assert stale['status']=='REJECTED'
                    current=await call(a,'view_cart',{});assert current['data']['items'][0]['quantity']==2
                report['checks'].append('official_mcp_cross_process_cart_lifecycle_fence_and_recovery')
            asyncio.run(exercise())
        finally:stop(p)
    def connected_cart_recovery(phase):
        # Two TCP application processes; loss hook affects only the first. The
        # authoritative add still crosses the official MCP transport.
        ports=(args.port+(8 if phase=='AFTER' else 10),args.port+(9 if phase=='AFTER' else 11))
        marker=output/('cart-loss-'+phase);marker.write_text('armed');processes=[]
        def launch(port,armed):
            isolated={**env,'TWIGGY_TEST_CART_LOSS_MARKER':str(marker if armed else output/'never-armed'),
                'TWIGGY_TEST_CART_LOSS_PHASE':phase,'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
            p=subprocess.Popen([sys.executable,'-m','uvicorn','tools.cart_loss_app_34:app','--host','127.0.0.1',
                '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log);processes.append(p)
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError('Cart recovery server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:return p
                except httpx.TransportError:pass
                time.sleep(.1)
            raise RuntimeError('Cart recovery readiness timeout')
        try:
            first=launch(ports[0],True);launch(ports[1],False)
            with httpx.Client(base_url=f'http://127.0.0.1:{ports[0]}',headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as owner, \
                 httpx.Client(base_url=f'http://127.0.0.1:{ports[1]}',headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as second, \
                 httpx.Client(base_url=f'http://127.0.0.1:{ports[1]}',headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as other:
                creds={'username':'synthetic_cart_loss_'+phase.lower(),'password':'synthetic-test-password'}
                profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
                assert owner.post('/api/genie/signup',json={**creds,'profile':profile}).status_code==202
                assert post(owner,'login',creds)['status']=='OK' and post(second,'login',creds)['status']=='OK'
                post(other,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
                with closing(sqlite3.connect(db)) as conn:
                    uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(creds['username'],)).fetchone()[0]
                op='synthetic_loss_'+phase.lower()+'_000001';wf='synthetic_workflow_loss_01'
                body={'dish_id':'economy','quantity':1,'operation':'add','expected_cart_version':0,'operation_id':op,'workflow_id':wf}
                failed=owner.post('/api/genie/cart',json=body);assert failed.status_code==503 and not marker.exists()
                with closing(sqlite3.connect(db)) as conn:
                    pending=conn.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,op)).fetchone()[0]
                    assert pending==('COMMITTED_PENDING_ACK' if phase=='AFTER' else 'DISPATCH_PENDING')
                    assert conn.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=?',(uid,)).fetchone()[0]==(1 if phase=='AFTER' else 0)
                # Same owner, different process: an incompatible new write is fenced.
                conflict=second.post('/api/genie/cart',json={**body,'operation_id':op+'x'})
                assert conflict.status_code==409
                assert second.get('/api/genie/cart/operations/'+op).status_code==200
                unrelated=post(other,'cart',{'dish_id':'economy','quantity':1,'operation':'add','expected_cart_version':0})
                assert unrelated['result']['status']=='OK'
                stop(first);processes.remove(first);first=launch(ports[0],True)
                assert post(owner,'login',creds)['status']=='OK'
                blocked=owner.post('/api/genie/cart',json={**body,'operation_id':op+'y'});assert blocked.status_code==409
                recovered=post(owner,'cart/operations/'+op+'/reconcile')
                assert recovered['status']==('COMMITTED' if phase=='AFTER' else 'NOT_COMMITTED')
                if phase=='AFTER':
                    retry=post(owner,'cart',body);assert retry['result']['data']['operation']['replayed']
                    assert state(uid)['items']=={'economy':1}
                else:
                    assert owner.post('/api/genie/cart',json=body).status_code==409
                    assert state(uid)['items']=={}
                assert state(uid)['orders']==0
                with closing(sqlite3.connect(db)) as conn:
                    assert conn.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,op)).fetchone()[0]==recovered['status']
                    assert conn.execute('SELECT count(*) FROM cart_outbox_v1 WHERE user_id=?',(uid,)).fetchone()[0]==(1 if phase=='AFTER' else 0)
                    event=(conn.execute('SELECT event_id FROM cart_outbox_v1 WHERE user_id=? AND operation_id=?',(uid,op)).fetchone() if phase=='AFTER' else None)
                if event:
                    for _ in range(2):
                        subprocess.run([sys.executable,'-m','tools.run_cart_outbox','--database',str(db),'--max-events','100'],
                                       cwd=ROOT,env=env,check=True,stdout=subprocess.DEVNULL)
                    with closing(sqlite3.connect(db)) as conn:
                        assert conn.execute('SELECT state FROM cart_outbox_v1 WHERE event_id=?',(event[0],)).fetchone()[0]=='DONE'
                        assert conn.execute('SELECT count(*) FROM cart_event_projection_v1 WHERE event_id=?',(event[0],)).fetchone()[0]==1
                    report['checks'].append('cart_outbox_separate_process_duplicate_safe_projection')
                report['checks'].append('tcp_cart_'+phase.lower()+'_restart_fence_reconciliation')
        finally:
            for p in processes:stop(p)
    def connected_cart_operation():
        nonlocal server
        creds={'username':'synthetic_cart_operation','password':'synthetic-test-password'}
        profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
        op='synthetic_operation_0001';workflow='synthetic_workflow_00001'
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as owner, \
             httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as other:
            assert owner.post('/api/genie/signup',json={**creds,'profile':profile}).status_code==202
            assert post(owner,'login',creds)['status']=='OK'
            post(other,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn:
                uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(creds['username'],)).fetchone()[0]
            args={'dish_id':'economy','quantity':1,'operation':'add','expected_cart_version':0,
                  'operation_id':op,'workflow_id':workflow}
            first=post(owner,'cart',args);assert first['result']['status']=='OK'
            assert first['result']['data']['operation']['status']=='COMMITTED'
            assert other.get('/api/genie/cart/operations/'+op).json()['status']=='UNKNOWN'
            retry=post(owner,'cart',args);assert retry['result']['data']['operation']['replayed'] is True
            conflict=post(owner,'cart',{**args,'quantity':2});assert conflict['result']['status']=='REJECTED'
            assert state(uid)['items']=={'economy':1} and state(uid)['orders']==0
            stop(server);server=None;server=start()
            assert post(owner,'login',creds)['status']=='OK'
            status=owner.get('/api/genie/cart/operations/'+op);status.raise_for_status()
            assert status.json()['status']=='COMMITTED' and status.json()['result_cart_version']==1
            retry=post(owner,'cart',args);assert retry['result']['data']['operation']['replayed'] is True
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=?',(uid,)).fetchone()[0]==1
            assert state(uid)['items']=={'economy':1} and state(uid)['orders']==0
            report['checks'].append('tcp_mcp_cart_operation_idempotent_owner_restart')
            report['not_covered'].append('post-restart provider continuation and unresolved external-service outcomes')
    def connected_provider_fallback(post_read=False,attempt_limit=False,post_commit=False):
        # Actual authenticated TCP/Genie/MCP route; only the two provider
        # transports are replaced by deterministic acceptance-only functions.
        port=args.port+(7 if post_commit else 6 if attempt_limit else 5 if post_read else 4);trace=output/('provider-post-commit.txt' if post_commit else 'provider-limit.txt' if attempt_limit else 'provider-post-read.txt' if post_read else 'provider-attempts.txt')
        isolated={**env,'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'synthetic','GROQ_MODEL':'primary-fixture',
            'OPENAI_API_KEY':'synthetic','OPENAI_MODEL':'secondary-fixture','TWIGGY_GROQ_FALLBACK_PROVIDER':'openai',
            'TWIGGY_TEST_PROVIDER_TRACE':str(trace),'TWIGGY_TEST_POST_READ':'1' if post_read else '0',
            'TWIGGY_TEST_ATTEMPT_LIMIT':'1' if attempt_limit else '0','TWIGGY_TEST_POST_COMMIT':'1' if post_commit else '0',
            'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
        p=subprocess.Popen([sys.executable,'-m','uvicorn','tools.provider_fallback_app_30:app','--host','127.0.0.1',
            '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log)
        try:
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError('Provider fallback server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:break
                except httpx.TransportError:pass
                time.sleep(.1)
            else:raise RuntimeError('Provider fallback server readiness timeout')
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client:
                creds={'username':'synthetic_provider_commit' if post_commit else 'synthetic_provider_limit' if attempt_limit else 'synthetic_provider_post_read' if post_read else 'synthetic_provider_fallback','password':'synthetic-test-password'}
                profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
                assert client.post('/api/genie/signup',json={**creds,'profile':profile}).status_code==202
                assert post(client,'login',creds)['status']=='OK'
                with closing(sqlite3.connect(db)) as conn:
                    uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(creds['username'],)).fetchone()[0]
                before=state(uid)
                response=client.post('/api/genie/chat',json={'message':'Add economy' if post_commit else 'Hello there'});response.raise_for_status()
                if post_commit:
                    assert 'earlier cart update succeeded' in response.text
                    assert trace.read_text().splitlines()==['groq','groq','openai','committed-result-preserved']
                    after=state(uid);assert after['items']=={'economy':1} and after['orders']==0
                    with closing(sqlite3.connect(db)) as conn:
                        assert conn.execute('SELECT count(*) FROM cart_operations_v1 WHERE user_id=?',(uid,)).fetchone()[0]==1
                else:
                    assert ('provider request budget was exhausted' if attempt_limit else 'Synthetic fallback response.') in response.text
                    assert trace.read_text().splitlines()==(['groq'] if attempt_limit else ['groq','groq','openai','authoritative-read-result-preserved'] if post_read else ['groq','openai'])
                    assert state(uid)==before and before['orders']==0 and before['items']=={}
            report['checks'].append('authenticated_tcp_committed_cart_provider_fallback_duplicate_blocked' if post_commit else 'authenticated_tcp_shared_provider_attempt_exhaustion' if attempt_limit else 'authenticated_tcp_provider_fallback_after_read_only_tool' if post_read else 'authenticated_tcp_deterministic_provider_fallback_no_mutation')
            limitation='live provider behavior and broader post-mutation provider continuation'
            if limitation not in report['not_covered']:report['not_covered'].append(limitation)
        finally:stop(p)
    def tcp_postcommit_response_loss():
        # Real TCP + official MCP. The isolated test-only entrypoint discards the
        # MCP success only after place_order has committed; it never changes DB.
        port=args.port+3; marker=output/'inject-response-loss'; processes=[]
        isolated={**env,'TWIGGY_TEST_LOSS_MARKER':str(marker),'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
        def launch():
            p=subprocess.Popen([sys.executable,'-m','uvicorn','tools.response_loss_app_29:app','--host','127.0.0.1',
                '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log)
            processes.append(p)
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError('Response-loss server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:return p
                except httpx.TransportError:pass
                time.sleep(.1)
            raise RuntimeError('Response-loss server readiness timeout')
        try:
            process=launch()
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',headers={'X-Twiggy-Request':'1'},
                              timeout=30,trust_env=False) as client:
                credentials={'username':'synthetic_loss_recovery','password':'synthetic-test-password'}
                profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
                assert client.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
                assert post(client,'login',credentials)['status']=='OK'
                with closing(sqlite3.connect(db)) as conn:
                    uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
                    version_row=conn.execute('SELECT version FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
                    version=version_row[0] if version_row else 0
                edited=post(client,'cart',{'dish_id':'economy','quantity':1,'operation':'add','expected_cart_version':version})
                assert edited['result']['status']=='OK'
                preview=post(client,'preview');assert preview['status']=='OK'
                marker.write_text('armed')
                approval={'stage':'order','review_id':preview['preview']['review_id']}
                result=post(client,'approve',approval)
                assert result['status']=='UNKNOWN' and not marker.exists()
                with closing(sqlite3.connect(db)) as conn:
                    rows=conn.execute('SELECT id FROM orders WHERE user_id=?',(uid,)).fetchall()
                    assert len(rows)==1;order_id=rows[0][0]
                replay=post(client,'approve/retry',approval)
                assert replay['status']=='OK' and replay['order']['order_id']==order_id and replay['retry'] and replay['read_only']
                denied=post(client,'approve/retry',{'stage':'order','review_id':'not-the-correct-review-id'})
                assert denied['status']=='REJECTED'
                with httpx.Client(base_url=f'http://127.0.0.1:{port}',headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as other:
                    post(other,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
                    assert post(other,'approve/retry',approval)['status']=='REJECTED'
                fenced=client.post('/api/genie/cart',json={'dish_id':'economy','quantity':1,'operation':'add'})
                assert fenced.status_code==409
                stop(process);processes.remove(process);process=launch()
                replay=post(client,'approve/retry',approval)
                assert replay['status']=='OK' and replay['order']['order_id']==order_id and replay['retry'] and replay['read_only']
                recovered=post(client,'recover')
                assert recovered['status']=='OK' and recovered['order']['order_id']==order_id and recovered['read_only']
                with closing(sqlite3.connect(db)) as conn:
                    assert conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]==1
                report['checks'].append('tcp_mcp_postcommit_response_loss_restart_recovery')
                report['checks'].append('genie_postloss_read_only_approval_retry_restart')
                report['not_covered'].remove('tcp duplicate checkout, counterfactual race and response-loss recovery')
                report['not_covered'].append('tcp duplicate checkout, counterfactual race and idempotent retry after response loss')
        finally:
            for p in processes:stop(p)
    def tcp_competing_requirements():
        # Two actual uvicorn processes, separate authenticated sessions and TCP
        # ports. The acceptance-only entrypoint gates immediately before batch().
        gate=output/'tcp-race-gate';gate.mkdir(mode=0o700)
        processes=[]
        ports=(args.port+1,args.port+2)
        def launch(port):
            isolated={**env,'TWIGGY_TEST_RACE_DIR':str(gate),'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
            p=subprocess.Popen([sys.executable,'-m','uvicorn','tools.tcp_race_app_28:app','--host','127.0.0.1',
                '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log)
            processes.append(p)
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError('TCP race server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:return
                except httpx.TransportError:pass
                time.sleep(.1)
            raise RuntimeError('TCP race server readiness timeout')
        try:
            for port in ports:launch(port)
            clients=[httpx.Client(base_url=f'http://127.0.0.1:{port}',headers={'X-Twiggy-Request':'1'},
                                  timeout=20,trust_env=False) for port in ports]
            try:
                a,b=clients; credentials={'username':'synthetic_tcp_race','password':'synthetic-test-password'}
                profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
                assert a.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
                assert post(a,'login',credentials)['status']=='OK' and post(b,'login',credentials)['status']=='OK'
                post(a,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
                with closing(sqlite3.connect(db)) as conn:
                    uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
                    version=conn.execute('SELECT version FROM cart_settings WHERE user_id=?',(uid,)).fetchone()[0]
                reviews=[]
                for client,quantity in zip(clients,(2,3)):
                    reviews.append(post(client,'meal-intent/review/batch',{'expected_revision':1,'expected_cart_version':version,
                        'operations':[{'expected_revision':1,'operation':'set_quantity','slot_id':'meal','quantity':quantity}]}))
                (gate/'armed').write_text('armed')
                def apply(i):return post(clients[i],'meal-intent/review/apply',{'review_id':reviews[i]['review_id']})
                with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(apply,(0,1)))
                assert len(list(gate.glob('arrived-*')))==2
                assert sorted(x['status'] for x in results)==['OK','REJECTED']
                with closing(sqlite3.connect(db)) as conn:
                    revision,payload=conn.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
                    assert revision==2 and json.loads(payload)['slots'][0]['quantity'] in (2,3)
                    assert conn.execute('SELECT count(*) FROM cart_items WHERE user_id=?',(uid,)).fetchone()[0]==0
                    assert conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]==0
                report['checks'].append('tcp_two_process_authenticated_competing_requirement_changes')
                report['not_covered'].remove('parallel concurrent mutations')
                report['not_covered'].append('tcp duplicate checkout, counterfactual race and response-loss recovery')
            finally:
                for client in clients:client.close()
        finally:
            for process in processes:stop(process)
    def tcp_counterfactual_race():
        # Two separately authenticated application processes approve the same
        # reviewed budget witness at a synchronized transaction boundary.
        gate=output/'tcp-counterfactual-gate';gate.mkdir(mode=0o700)
        processes=[];ports=(args.port+1,args.port+2)
        def launch(port):
            isolated={**env,'TWIGGY_TEST_RACE_DIR':str(gate),'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'}
            process=subprocess.Popen([sys.executable,'-m','uvicorn','tools.tcp_race_app_28:app','--host','127.0.0.1',
                '--port',str(port),'--no-access-log'],cwd=ROOT,env=isolated,stdout=log,stderr=log)
            processes.append(process)
            for _ in range(100):
                if process.poll() is not None:raise RuntimeError('Counterfactual race server exited')
                try:
                    if httpx.get(f'http://127.0.0.1:{port}/ready',timeout=1,trust_env=False).status_code==200:return
                except httpx.TransportError:pass
                time.sleep(.1)
            raise RuntimeError('Counterfactual race server readiness timeout')
        try:
            for port in ports:launch(port)
            clients=[httpx.Client(base_url=f'http://127.0.0.1:{port}',headers={'X-Twiggy-Request':'1'},timeout=20,trust_env=False) for port in ports]
            try:
                first,second=clients
                credentials={'username':'synthetic_counterfactual_race','password':'synthetic-test-password'}
                profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500,'address':'Synthetic address'}
                assert first.post('/api/genie/signup',json={**credentials,'profile':profile}).status_code==202
                assert post(first,'login',credentials)['status']=='OK' and post(second,'login',credentials)['status']=='OK'
                post(first,'meal-intent',{'expected_revision':0,'operation':'add_slot','slot_id':'meal','quantity':1})
                post(first,'meal-intent',{'expected_revision':1,'operation':'set_requirements','slot_id':'meal',
                    'requirements':{'diet':'jain','budget_paise':11000}})
                with closing(sqlite3.connect(db)) as conn:
                    uid=conn.execute('SELECT user_id FROM accounts WHERE username=?',(credentials['username'],)).fetchone()[0]
                body={'expected_revision':2,'candidates':{'meal':['nonjain-cheap','replacement']},'slot_id':'meal'}
                reviews=[post(client,'meal-intent/counterfactual/review',body) for client in clients]
                assert all(review['witness']['sufficient_for_witness_paise']==12000 for review in reviews)
                (gate/'armed').write_text('armed')
                def apply(index):return post(clients[index],'meal-intent/review/apply',{'review_id':reviews[index]['review_id']})
                with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(apply,(0,1)))
                assert len(list(gate.glob('arrived-*')))==2
                assert sorted(result['status'] for result in results)==['OK','REJECTED']
                with closing(sqlite3.connect(db)) as conn:
                    revision,payload=conn.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
                    slots=json.loads(payload)['slots']
                    assert revision==3 and len(slots)==1 and slots[0]['requirements']['budget_paise']==12000
                    assert conn.execute('SELECT count(*) FROM cart_items WHERE user_id=?',(uid,)).fetchone()[0]==0
                    assert conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]==0
                report['checks'].append('two_process_reviewed_counterfactual_race_one_commit')
                if 'counterfactual race' in report['not_covered']:report['not_covered'].remove('counterfactual race')
            finally:
                for client in clients:client.close()
        finally:
            for process in processes:stop(process)

    try:
        server=start()
        if args.spice_only:
            report['not_covered']=['legacy optimization scenarios','parallel concurrent mutations','browser acceptance','graph selective invalidation','merchant-only and stale clarification connected variants','proactive locked and incomplete connected variants','receipt tampering connected variants']
            spice_impact_variant()
            tcp_competing_requirements()
            tcp_postcommit_response_loss()
            connected_provider_fallback()
            connected_provider_fallback(post_read=True)
            connected_provider_fallback(attempt_limit=True)
            connected_provider_fallback(post_commit=True)
            connected_cart_operation()
            connected_cart_recovery('AFTER')
            connected_cart_recovery('BEFORE')
            direct_mcp_cart_lifecycle()
            connected_mcp_checkout_race_and_loss()
            tcp_counterfactual_race()
            assert asyncio.run(sdk_retry(base)); report['checks'].append('eight_mcp_tools_and_idempotent_retry')
        else:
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
                    contract=option['review']['solver_contract']
                    assert contract['solver_mode']=='EXACT_BRANCH_AND_BOUND'
                    assert contract['declared_search_space']==9
                    assert contract['explored_combinations']+contract['pruned_combinations']==9
                    assert contract['pruned_combinations']>0 and not contract['candidate_generation_complete']
                    assert contract['pareto_completeness']=='COMPLETE_WITHIN_DECLARED_SPACE'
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
                report['checks'] += ['exact_solver_contract_and_budget_pruning','reviewed_scoped_change','cart_preserved','stale_checkout_rejected',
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
            quantity_and_lock_variants(); interleaved_revision_variant(); bounded_initial_allocation(); bounded_reviewed_repair()
            assert asyncio.run(sdk_retry(base)); report['checks'].append('eight_mcp_tools_and_idempotent_retry')
            unknown_catalog_variant(); interacting_constraint_variant(); shared_budget_variant(); multiple_conflicts_variant(); shared_scoped_interaction_variant(); spice_impact_variant()
        report['status']='PARTIAL_PASS'
    finally:
        if server is not None: stop(server)
        log.close(); report['duration_seconds']=round(time.monotonic()-started,3)
        report['source_unchanged']=sha256(source_manifest.manifest().encode()).hexdigest()==source_hash
        if not report['source_unchanged']: report['status']='FAIL'
        (output/'result.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))


if __name__=='__main__': main()
