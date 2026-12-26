"""Bounded budget/reconciliation acceptance: real local HTTP, MCP and SQLite.

Run only inside an independently established loopback-only environment. The
fixture and all orders are synthetic. This is not generalized Phase A2 or
browser acceptance.
"""
import argparse
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import httpx

from tools.connected_recommendation_acceptance import sdk_check

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=ROOT/'data/fixtures/independent_catalog'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--port',type=int,default=18886)
    args=parser.parse_args()
    if not 1024<=args.port<=65535: parser.error('Use an unprivileged port.')
    from tools.loopback_namespace_probe import main as preflight
    preflight()
    output=args.output.absolute()
    if output.resolve().is_relative_to(ROOT): parser.error('Output must be outside project.')
    os.umask(0o077); output.mkdir(mode=0o700)
    db=output/'catalog.sqlite3';audit=output/'import-audit.json'
    env={'PATH':'/usr/bin:/bin','HOME':str(output),'TWIGGY_PROVIDER':'demo',
         'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
         'TWIGGY_MCP_URL':f'http://127.0.0.1:{args.port}/mcp','NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1'}
    command=[sys.executable,'-m','tools.import_catalog','--format','json','--mapping',str(FIXTURE/'mapping.json'),
        '--restaurants',str(FIXTURE/'restaurants.json'),'--dishes',str(FIXTURE/'dishes.json'),
        '--source','independent-synthetic-v1','--availability','strict','--audit',str(audit),'--database',str(db)]
    subprocess.run(command,cwd=ROOT,env=env,check=True,stdout=subprocess.DEVNULL)
    with closing(sqlite3.connect(db)) as conn:
        catalog=json.loads(conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
    combinations=[]
    for restaurant in catalog:
        if restaurant['city']!='Mysuru' or restaurant['open'] is not True: continue
        dishes=[d for d in restaurant['dishes'] if d.get('kind')=='veg' and d.get('available') is True
                and d.get('allergens')==[] and type(d.get('price_paise')) is int]
        for preserved in dishes:
            for expensive in dishes:
                for replacement in dishes:
                    if len({preserved['id'],expensive['id'],replacement['id']})!=3: continue
                    if max(preserved['price_paise'],replacement['price_paise'])>=expensive['price_paise']: continue
                    if preserved['price_paise']+expensive['price_paise']>50000: continue
                    combinations.append((preserved,expensive,replacement))
    if not combinations: raise RuntimeError('Synthetic fixture lacks a suitable budget repair case')
    preserved,expensive,replacement=min(combinations,key=lambda x:(-x[0]['price_paise'],x[1]['price_paise'],x[2]['id']))
    budget=preserved['price_paise']+replacement['price_paise']
    cap=max(preserved['price_paise'],replacement['price_paise'])
    log=open(output/'server.log','x',encoding='utf-8');server=None;start=time.monotonic()
    report={'classification':'bounded real HTTP/MCP/SQLite; synthetic catalog; demo provider',
            'status':'FAIL','checks':[],'not_covered':['meal locks and scoped budgets','dedicated browser acceptance']}
    try:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
            '--port',str(args.port),'--no-access-log'],cwd=ROOT,env=env,stdout=log,stderr=log)
        base=f'http://127.0.0.1:{args.port}'
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client, \
             httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as stranger:
            for _ in range(100):
                if server.poll() is not None: raise RuntimeError('Server exited before readiness')
                try:
                    if client.get('/ready').status_code==200: break
                except httpx.TransportError: pass
                time.sleep(.1)
            else: raise RuntimeError('Server readiness timeout')
            def post(c,route,body=None):
                response=c.post('/api/genie/'+route,json=body or {});response.raise_for_status();return response.json()
            profile={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':500}
            session=post(client,'session',profile);post(stranger,'session',{'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
            with closing(sqlite3.connect(db)) as conn: uid=conn.execute('SELECT min(id) FROM users').fetchone()[0]
            cart=session['cart']
            for dish in (preserved,expensive):
                result=post(client,'cart',{'dish_id':dish['id'],'quantity':1,'operation':'add','expected_cart_version':cart['cart_version'],'cart_scope':session['cart_scope']})
                assert result['result']['status']=='OK';cart=result['cart']
            old=post(client,'preview');assert old['status']=='OK'
            review=post(client,'budget-reconciliation/review',{'expected_cart_version':cart['cart_version'],
                'budget_paise':budget,'per_item_budget_paise':cap,'clear_per_item_budget':False})
            assert review['status']=='RECONCILIATION_REQUIRED' and review['proposals']
            entry=review['proposals'][0];impact=entry['review']['requirement_impact']
            assert impact['outcome']=='RECONCILIATION_REQUIRED' and impact['replacement_search']=='NOT_SEARCHED'
            assert post(stranger,'proposals/apply',{'proposal_id':entry['proposal_id']})['status']=='REJECTED'
            with closing(sqlite3.connect(db)) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={preserved['id']:1,expensive['id']:1}
            applied=post(client,'proposals/apply',{'proposal_id':entry['proposal_id']})
            assert applied['status']=='OK' and not applied['cart']['checkout_ready']
            assert post(client,'approve',{'stage':'order','review_id':old['preview']['review_id']})['status']=='REJECTED'
            with closing(sqlite3.connect(db)) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={preserved['id']:1,expensive['id']:1}
            choices=post(client,'repair-choices');assert choices['status']=='OK'
            ids=[item['id'] for item in choices['choices']]
            assert replacement['id'] in ids
            slots=[[item['dish_id'],*ids] for item in choices['items'] for _ in range(item['quantity'])]
            slots=[list(dict.fromkeys(slot)) for slot in slots]
            repair=post(client,'proposals',{'kind':'repair','slots':slots,'expected_cart_version':choices['cart_version']})
            assert repair['status']=='FEASIBLE' and repair['proposals']
            candidate=repair['proposals'][0];assert candidate['review']['verification']['status']=='VERIFIED'
            selected=candidate['review']['items']
            assert selected.get(preserved['id'])==1 and sum(selected.values())==2
            # Independently calculate fixture prices and dietary/allergen facts.
            indexed={d['id']:d for r in catalog for d in r['dishes']}
            assert sum(indexed[k]['price_paise']*v for k,v in selected.items())<=budget
            assert all(indexed[k]['price_paise']<=cap and indexed[k]['kind']=='veg' and indexed[k]['allergens']==[] and indexed[k]['available'] is True for k in selected)
            with closing(sqlite3.connect(db)) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={preserved['id']:1,expensive['id']:1}
            assert post(client,'proposals/apply',{'proposal_id':candidate['proposal_id']})['status']=='OK'
            assert post(client,'proposals/apply',{'proposal_id':candidate['proposal_id']})['status']=='REJECTED'
            fresh=post(client,'preview');assert fresh['status']=='OK'
            approval={'stage':'order','review_id':fresh['preview']['review_id']}
            assert post(client,'approve',approval)['status']=='OK'
            assert post(client,'approve',approval)['status']=='REJECTED'
            with closing(sqlite3.connect(db)) as conn:
                rows=conn.execute('SELECT snapshot FROM orders WHERE user_id=?',(uid,)).fetchall();assert len(rows)==1
                saved=json.loads(rows[0][0]);assert {x['dish_id']:x['quantity'] for x in saved['items']}==selected
            report['checks']=['budget_review_without_cart_mutation','cross_account_denied','stale_checkout_rejected',
                'verified_repair_preserves_selection','atomic_repair_and_duplicate_denial','one_persisted_order']
        asyncio.run(sdk_check(base));report['checks'].append('official_mcp_sdk_transport')
        report['status']='PARTIAL_PASS'
    finally:
        if server is not None:
            server.terminate()
            try:server.wait(timeout=8)
            except subprocess.TimeoutExpired:server.kill();server.wait()
        log.close();report['duration_seconds']=round(time.monotonic()-start,3)
        (output/'result.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))
if __name__=='__main__':main()
