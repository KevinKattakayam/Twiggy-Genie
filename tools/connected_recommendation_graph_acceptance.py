"""Dedicated recommendation graph recomputation check over real local HTTP/MCP and SQLite.

This is not full Phase A2 acceptance: browser workflows and unsupported
refinements are intentionally reported as untested. No model is used.
Run only in a separately established loopback-only environment.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import httpx

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=ROOT/'data/fixtures/independent_catalog'


def event_frames(text):
    result=[]
    for frame in text.split('\n\n'):
        lines=frame.splitlines()
        kind=next((x[7:] for x in lines if x.startswith('event: ')),None)
        raw=next((x[6:] for x in lines if x.startswith('data: ')),None)
        if kind and raw: result.append((kind,json.loads(raw)))
    return result


async def sdk_check(base):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with httpx.AsyncClient(timeout=20,trust_env=False) as client:
        issued=await client.post(base+'/api/eval/token',json={'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
        issued.raise_for_status(); token=issued.json()['token']
    async with AsyncExitStack() as stack:
        http=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=20,trust_env=False))
        read,write,_=await stack.enter_async_context(streamable_http_client(base+'/mcp',http_client=http))
        sdk=await stack.enter_async_context(ClientSession(read,write)); await sdk.initialize()
        names={item.name for item in (await sdk.list_tools()).tools}
        assert names == {'search_restaurants','get_menu','add_to_cart','view_cart','preview_order','place_order','track_order','cancel_order'}
        result=(await sdk.call_tool('view_cart',{})).structuredContent
        assert result['status']=='OK' and result['data']['items']==[]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True,help='New private directory outside project')
    parser.add_argument('--port',type=int,default=18885)
    args=parser.parse_args()
    if not 1024<=args.port<=65535: parser.error('Use an unprivileged port.')
    # Never start services or tests unless the operator's surrounding network
    # namespace passes the same fail-closed preflight used by the regression.
    from tools.loopback_namespace_probe import main as isolation_preflight
    isolation_preflight()
    output=args.output.absolute()
    if output.resolve().is_relative_to(ROOT): parser.error('Output must be outside the project.')
    os.umask(0o077); output.mkdir(mode=0o700)
    db=output/'catalog.sqlite3'; audit=output/'import-audit.json'
    environment={'PATH':'/usr/bin:/bin','HOME':str(output),'TWIGGY_PROVIDER':'demo',
                 'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
                 'TWIGGY_MCP_URL':f'http://127.0.0.1:{args.port}/mcp','NO_PROXY':'*','PYTHONDONTWRITEBYTECODE':'1'}
    command=[sys.executable,'-m','tools.import_catalog','--format','json',
        '--mapping',str(FIXTURE/'mapping.json'),'--restaurants',str(FIXTURE/'restaurants.json'),
        '--dishes',str(FIXTURE/'dishes.json'),'--source','independent-synthetic-v1',
        '--availability','strict','--audit',str(audit),'--database',str(db)]
    subprocess.run(command,cwd=ROOT,env=environment,check=True,stdout=subprocess.DEVNULL)
    with sqlite3.connect(db) as conn:
        catalog=json.loads(conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
        pairs=[(a,b) for r in catalog if r['city']=='Mysuru' and r['open']
               for a in r['dishes'] for b in r['dishes']
               if a.get('kind')=='veg' and b.get('kind')=='veg' and a.get('available') is True and b.get('available') is True
               and a.get('jain_friendly') is False and b.get('jain_friendly') is True
               and a.get('allergens')==[] and b.get('allergens')==[]
               and type(a.get('price_paise')) is int and type(b.get('price_paise')) is int
               and a['price_paise']+b['price_paise']<50000 and b['price_paise']*2<50000]
        target,preserved=min(pairs,key=lambda pair:(pair[0]['price_paise']+pair[1]['price_paise'],pair[0]['id'],pair[1]['id']))
    log=open(output/'server.log','x',encoding='utf-8')
    server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
        '--port',str(args.port),'--no-access-log'],cwd=ROOT,env=environment,stdout=log,stderr=log)
    base=f'http://127.0.0.1:{args.port}'; started=time.monotonic()
    report={'classification':'bounded real HTTP/MCP/SQLite; independent synthetic catalog; scripted demo',
            'status':'FAIL','checks':[], 'not_covered':['other refinement forms','dedicated browser acceptance','selective invalidation','parallel mutations','unknown fact and no-replacement connected variants']}
    try:
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as client, \
             httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=30,trust_env=False) as stranger:
            for _ in range(100):
                if server.poll() is not None: raise RuntimeError('server exited')
                try:
                    if client.get('/ready').status_code==200: break
                except httpx.TransportError: pass
                time.sleep(.1)
            else: raise RuntimeError('server readiness timeout')
            def post(route,body=None):
                response=client.post('/api/genie/'+route,json=body or {}); response.raise_for_status(); return response.json()
            profile={'diet':'veg','allergens':[],'city':'Mysuru','budget':500,'address':'Synthetic test address'}
            synthetic_login={'username':'synthetic_recommendation_user','password':'synthetic-test-password'}
            assert client.post('/api/genie/signup',json={**synthetic_login,'profile':profile}).status_code==202
            assert post('login',synthetic_login)['status']=='OK'
            assert client.get('/api/genie/state').json()['provider']=='demo'
            other=stranger.post('/api/genie/session',json={'diet':'veg','allergens':[],'city':'Mysuru','budget':500}); other.raise_for_status()
            with sqlite3.connect(db) as conn:
                uid=conn.execute('SELECT min(id) FROM users').fetchone()[0]
            response=client.post('/api/genie/chat',json={'message':'find vegetarian '+target['name']+' without soy'})
            response.raise_for_status(); frames=event_frames(response.text)
            recommendations=[data for kind,data in frames if kind=='recommendations']; assert len(recommendations)==1
            assert not [data for kind,data in frames if kind=='error']
            evidence=recommendations[0]['grounded_evidence']; assert evidence['status']=='OK' and evidence['read_only']
            assert evidence['request_requirements']['values']['requested_diet']=='veg'
            assert evidence['request_requirements']['values']['request_allergens']==['soy']
            question=evidence['request_intelligence']['clarification']; assert question['reason']=='quantity_provenance'
            quantity_answer={'context_id':evidence['context_id'],'request_id':evidence['request_id'],
                  'expected_revision':evidence['draft_revision'],'clarification_id':question['clarification_id'],'quantity':1}
            assert stranger.get('/api/genie/requests/'+evidence['request_id']).status_code==404
            assert stranger.post('/api/genie/recommendations/clarification/quantity',json=quantity_answer).json()['status']=='REJECTED'
            checked=post('recommendations/clarification/quantity',quantity_answer)
            assert checked['status']=='OK' and checked['read_only']
            requirements=post('recommendations/requirements/review',{'context_id':checked['context_id'],
                'request_id':checked['request_id'],'expected_revision':checked['draft_revision'],
                'expected_cart_version':checked['cart_version']})
            applied=post('proposals/apply',{'proposal_id':requirements['proposals'][0]['proposal_id']})
            assert applied['status']=='OK'
            checked=applied['continuation']['grounded_evidence']
            assert checked['status']=='OK' and not checked['read_only']
            candidate=next(d for d in checked['candidates'] if d['candidate_id']==target['id'])
            assert candidate['status']=='VERIFIED' and candidate['food_subtotal_paise']==target['price_paise']
            assert candidate['quantity']==1 and candidate['allergens']==target['allergens']
            assert candidate['constraint_evidence']['diet']['status']=='met'
            assert candidate['request_constraint_evidence']['allergens']=='met'
            stolen={'context_id':checked['context_id'],'candidate_id':target['id'],'quantity':1,
                    'expected_cart_version':checked['cart_version']}
            assert stranger.post('/api/genie/recommendations/selection/review',json=stolen).status_code in (409,410)
            assert post('recommendations/clarification/quantity',quantity_answer)['status']=='REJECTED'
            assert post('recommendations/verify',{'context_id':evidence['context_id'],'candidate_ids':[target['id']]})['status'] in ('REJECTED','STALE')
            report['checks'].extend(['constrained_request_and_review','owner_bound_quantity_and_stale_context','independently_verified_card'])
            # Compare a real previously verified candidate against an independently
            # reloaded catalog after a controlled price change. The stale context
            # is never used for a mutation; restore fixture bytes before restart.
            with sqlite3.connect(db) as conn:
                original_catalog=conn.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                changed_catalog=json.loads(original_catalog)
                changed_dish=next(d for r in changed_catalog for d in r['dishes'] if d['id']==target['id'])
                changed_dish['price_paise']+=1
                conn.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(changed_catalog),))
            try:
                compared=post('recommendations/recompute',{'context_id':checked['context_id']})
                assert compared['status']=='STALE' and compared['authorization']=='NOT_GRANTED'
                assert compared['comparison']['required']==1 and compared['comparison']['graph_selected']==1
                assert compared['comparison']['missed']==0 and compared['comparison']['unnecessary']==0
                assert compared['decisions'][0]['fresh_feasibility']=='VERIFIED'
                assert compared['decisions'][0]['actionable_reference_stale'] and not compared['decisions'][0]['read_only_reusable']
                assert stranger.post('/api/genie/recommendations/recompute',json={'context_id':checked['context_id']}).status_code==409
                stale=client.post('/api/genie/recommendations/selection/review',json={'context_id':checked['context_id'],
                    'candidate_id':target['id'],'quantity':1,'expected_cart_version':checked['cart_version']})
                assert stale.status_code==409
                with sqlite3.connect(db) as conn: assert not conn.execute('SELECT 1 FROM cart_items WHERE user_id=?',(uid,)).fetchall()
            finally:
                with sqlite3.connect(db) as conn:conn.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original_catalog,))
            report['checks'].append('recommendation_graph_and_independent_price_recomputation')
            # Replace the server process and re-authenticate the synthetic owner.
            # Old candidate references must not survive; the draft may be searched again.
            old_context=checked['context_id']; draft_id=checked['request_id']; draft_revision=checked['draft_revision']
            server.terminate(); server.wait(timeout=8)
            server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
                '--port',str(args.port),'--no-access-log'],cwd=ROOT,env=environment,stdout=log,stderr=log)
            for _ in range(100):
                if server.poll() is not None: raise RuntimeError('server restart failed')
                try:
                    if client.get('/ready').status_code==200: break
                except httpx.TransportError: pass
                time.sleep(.1)
            else: raise RuntimeError('server restart readiness timeout')
            assert post('login',synthetic_login)['status']=='OK'
            restored=client.get('/api/genie/requests/'+draft_id); restored.raise_for_status()
            assert restored.json()['revision']==draft_revision and restored.json()['requires_fresh_search']
            assert post('recommendations/verify',{'context_id':old_context,'candidate_ids':[target['id']],'quantity':1})['status']=='REJECTED'
            checked=post('requests/'+draft_id+'/resume',{'expected_revision':draft_revision})
            assert checked['status']=='OK' and checked['context_id']!=old_context and checked['request_id']==draft_id
            assert not checked['read_only']
            report['checks'].append('reauthenticated_restart_requires_fresh_evidence')
            with sqlite3.connect(db) as conn: assert not conn.execute('SELECT 1 FROM cart_items WHERE user_id=?',(uid,)).fetchall()
            # A temporary draft refinement changes no cart and requires fresh evidence.
            refinement={'expected_revision':checked['draft_revision'],'edits':[{'operation':'replace','field':'quantity','value':2}, {'operation':'replace','field':'diet','value':'veg'}]}
            # Sessions are process-local. Establish a new, different user session
            # after restart before asserting ownership denial.
            other=stranger.post('/api/genie/session',json={'diet':'veg','allergens':[],'city':'Mysuru','budget':500})
            other.raise_for_status()
            denied=stranger.post('/api/genie/requests/'+draft_id+'/refine',json=refinement)
            assert denied.status_code==409, f'Cross-account refinement returned {denied.status_code}'
            prior_context=checked['context_id']
            revised=post('requests/'+draft_id+'/refine',refinement)
            assert revised['status']=='OK' and revised['revision']==checked['draft_revision']+1
            assert not revised['cart_changed'] and not revised['selection_authorized']
            assert post('recommendations/verify',{'context_id':prior_context,'candidate_ids':[target['id']],'quantity':1})['status'] in ('REJECTED','STALE')
            with sqlite3.connect(db) as conn:
                saved=conn.execute('SELECT revision,state FROM commerce_requests WHERE request_id=? AND user_id=?',(draft_id,uid)).fetchone()
                assert saved[0]==revised['revision']
                assert next(x['value'] for x in json.loads(saved[1])['requirements'] if x['field']=='quantity')==2
                assert not conn.execute('SELECT 1 FROM cart_items WHERE user_id=?',(uid,)).fetchall()
            restored_quantity=post('requests/'+draft_id+'/refine',{'expected_revision':revised['revision'],
                'edits':[{'operation':'replace','field':'quantity','value':1}]})
            checked=post('requests/'+draft_id+'/resume',{'expected_revision':restored_quantity['revision']})
            assert checked['status']=='OK' and checked['context_id']!=prior_context and not checked['read_only']
            report['checks'].append('owner_bound_draft_refinement_and_fresh_evidence')
            review=post('recommendations/selection/review',{'context_id':checked['context_id'],
                'candidate_id':target['id'],'quantity':1,'expected_cart_version':checked['cart_version']})
            applied=post('proposals/apply',{'proposal_id':review['proposals'][0]['proposal_id']}); assert applied['status']=='OK'
            with sqlite3.connect(db) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={target['id']:1}
                assert conn.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]==0
            # Add a second, Jain-compatible selection through a fresh context.
            response=client.post('/api/genie/chat',json={'message':'find vegetarian '+preserved['name']+' without soy'})
            response.raise_for_status(); second=[data for kind,data in event_frames(response.text) if kind=='recommendations']
            assert len(second)==1
            evidence2=second[0]['grounded_evidence']; question2=evidence2['request_intelligence']['clarification']
            checked2=post('recommendations/clarification/quantity',{'context_id':evidence2['context_id'],
                'request_id':evidence2['request_id'],'expected_revision':evidence2['draft_revision'],
                'clarification_id':question2['clarification_id'],'quantity':1})
            assert checked2['status']=='OK' and not checked2['read_only']
            second_review=post('recommendations/selection/review',{'context_id':checked2['context_id'],
                'candidate_id':preserved['id'],'quantity':1,'expected_cart_version':checked2['cart_version']})
            assert post('proposals/apply',{'proposal_id':second_review['proposals'][0]['proposal_id']})['status']=='OK'
            with sqlite3.connect(db) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={target['id']:1,preserved['id']:1}
            old_preview=post('preview'); assert old_preview['status']=='OK'
            # Review a stricter current-order diet. Existing items are never removed.
            response=client.post('/api/genie/chat',json={'message':'jain '+preserved['name']+' under ₹500 total'})
            response.raise_for_status(); reviews=[data for kind,data in event_frames(response.text) if kind=='budget_review']
            assert len(reviews)==1 and reviews[0]['proposals'][0]['review']['snapshot']['checkout_ready'] is False
            changed=post('proposals/apply',{'proposal_id':reviews[0]['proposals'][0]['proposal_id']})
            assert changed['status']=='OK' and changed['cart']['checkout_ready'] is False
            assert post('approve',{'stage':'order','review_id':old_preview['preview']['review_id']})['status']=='REJECTED'
            with sqlite3.connect(db) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={target['id']:1,preserved['id']:1}
            choices=post('repair-choices'); assert choices['status']=='OK'
            ids=[item['id'] for item in choices['choices']]
            slots=[[item['dish_id'],*ids] for item in choices['items'] for _ in range(item['quantity'])]
            repair=post('proposals',{'kind':'repair','slots':slots,'expected_cart_version':choices['cart_version']})
            assert repair['status']=='FEASIBLE' and repair['proposals']
            repair_review=repair['proposals'][0]; impact=repair_review['review']['impact']
            assert next(x for x in impact['changes'] if x['dish_id']==preserved['id'])['preserved_quantity']==1
            assert impact['whole_cart_status']=='REQUIRES_REVIEW' and impact['individual_checks']
            assert repair_review['review']['verification']['status']=='VERIFIED'
            assert repair_review['review']['verification']['subtotal_paise']==preserved['price_paise']*2
            with sqlite3.connect(db) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={target['id']:1,preserved['id']:1}
            assert post('proposals/apply',{'proposal_id':repair_review['proposal_id']})['status']=='OK'
            assert post('proposals/apply',{'proposal_id':repair_review['proposal_id']})['status']=='REJECTED'
            with sqlite3.connect(db) as conn:
                assert dict(conn.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,)))=={preserved['id']:2}
            report['checks'].extend(['stricter_requirement_preserves_cart','stale_checkout_rejected',
                                     'reviewed_repair_preserves_unaffected_selection'])
            preview=post('preview'); assert preview['status']=='OK'
            approval={'stage':'order','review_id':preview['preview']['review_id']}
            assert post('approve',approval)['status']=='OK'
            assert post('approve',approval)['status']=='REJECTED'
            with sqlite3.connect(db) as conn:
                rows=conn.execute('SELECT snapshot FROM orders WHERE user_id=?',(uid,)).fetchall()
                assert len(rows)==1
                persisted=json.loads(rows[0][0])
                assert {item['dish_id']:item['quantity'] for item in persisted['items']}=={preserved['id']:2}
                assert persisted['constraints']['request_diet']=='jain' and 'soy' in persisted['constraints']['request_allergens']
            report['checks'].extend(['actual_cart_mutation_and_persistence','explicit_order_and_duplicate_approval'])
        asyncio.run(sdk_check(base)); report['checks'].append('official_mcp_sdk_local_transport')
        report['status']='PARTIAL_PASS'
    finally:
        server.terminate()
        try: server.wait(timeout=8)
        except subprocess.TimeoutExpired: server.kill(); server.wait()
        log.close(); report['duration_seconds']=round(time.monotonic()-started,3)
        with open(output/'recommendation-result.json','x',encoding='utf-8') as out: json.dump(report,out,indent=2)
    print(json.dumps(report,indent=2))


if __name__=='__main__': main()
