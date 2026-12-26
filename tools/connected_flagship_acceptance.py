"""Isolated connected acceptance: real HTTP/MCP/SQLite, deterministic mock Groq.

Creates a fresh disposable independent database and loopback server. It is not
live model evidence. No mock injection endpoint is installed in the application.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack
from collections import Counter
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx
from evals.organizer_tasks import parse_events

ROOT=Path(__file__).resolve().parents[1]

def synthetic_phase(messages):
    """Select the scripted response independently for each synthetic turn."""
    current=next((m.get('content','') for m in reversed(messages) if m.get('role')=='user'),'')
    text=current.split('\n\n',1)[0].casefold() if isinstance(current,str) else ''
    if re.search(r'\b(?:repair|fix)\b',text): return 'repair'
    if re.search(r'\b(?:basket|allocation)\b',text): return 'allocation'
    return 'intent'


def serve(database,port):
    with sqlite3.connect(database) as db:
        if db.execute('SELECT source FROM catalog_provenance').fetchone()!=('independent-synthetic-v1',):
            raise RuntimeError('Mock server requires the independent synthetic catalog.')
        if db.execute('SELECT count(*) FROM users').fetchone()[0]:
            raise RuntimeError('Mock server requires a fresh isolated database.')
        source=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
    jain_options=[d for r in source if r['city']=='Mysuru' and r['open'] for d in r['dishes']
                  if d.get('jain_friendly') is True and d.get('available') is True
                  and isinstance(d.get('allergens'),list) and 'peanut' not in d['allergens']]
    selected_jain=min(jain_options,key=lambda d:(d['price_paise'],d['id']))['id']
    os.environ.update({'TWIGGY_DEV_DB':str(database),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
        'TWIGGY_PROVIDER':'groq','GROQ_API_KEY':'mock-only-not-a-credential','GROQ_MODEL':'mock-flagship',
        'TWIGGY_MCP_URL':f'http://127.0.0.1:{port}/mcp'})
    from backend import groq
    calls=0
    async def synthetic_complete(_http,_key,_model,messages,_tools):
        nonlocal calls
        # The model stub is independent of prior sessions and skipped turns.
        # No app/service is mocked.
        calls+=1
        phase=synthetic_phase(messages)
        if phase=='intent':
            operations=[]
            for slot,diet,kind,qty in [('first','veg',None,1),('second','jain',None,1),('third','eggetarian','egg',2)]:
                requirements={'diet':diet}
                if kind: requirements['required_kind']=kind
                operations.extend([{'operation':'add_slot','slot_id':slot,'quantity':qty},
                                   {'operation':'set_requirements','slot_id':slot,'requirements':requirements}])
                if slot=='second':
                    operations.extend([{'operation':'select','slot_id':slot,'dish_id':selected_jain},
                                       {'operation':'lock','slot_id':slot}])
            name,args='review_meal_batch',{'operations':operations,'budget_paise':90000,'request_allergens':['peanut']}
        else: name,args='review_meal_basket',{'action':phase}
        return ({'role':'assistant','content':None,'tool_calls':[{'id':f'mock-{calls}','type':'function',
                'function':{'name':name,'arguments':json.dumps(args)}}]}, {'prompt_tokens':0,'completion_tokens':0})
    groq.complete=synthetic_complete
    import uvicorn
    uvicorn.run('backend.app:app',host='127.0.0.1',port=port,workers=1,access_log=False,log_level='warning')


def db_state(path,uid):
    with sqlite3.connect(path) as db:
        intent=db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone()
        allocation=db.execute('SELECT intent_revision,cart_version,assignment FROM meal_allocations WHERE user_id=?',(uid,)).fetchone()
        return {'intent':(intent[0],json.loads(intent[1])) if intent else None,
                'allocation':(allocation[0],allocation[1],json.loads(allocation[2])) if allocation else None,
                'cart':dict(db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=?',(uid,))),
                'orders':db.execute('SELECT count(*) FROM orders WHERE user_id=?',(uid,)).fetchone()[0]}


def oracle(path,uid,state):
    with sqlite3.connect(path) as db:
        catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
        diet,allergens,city,budget=db.execute('SELECT diet,allergens,city,budget FROM users WHERE id=?',(uid,)).fetchone()
        saved=db.execute('SELECT budget_paise,request_allergens FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    assert diet=='nonveg' and city=='Mysuru'
    restricted=set(json.loads(allergens)+json.loads(saved[1]))
    slots=state['intent'][1]['slots']; assignments=state['allocation'][2]
    assert set(assignments)=={s['id'] for s in slots}
    indexed={d['id']:(r,d) for r in catalog for d in r['dishes']}
    expected=Counter(); subtotal=0; venues=set()
    for slot in slots:
        did=assignments[slot['id']]; restaurant,dish=indexed[did]; req=slot.get('requirements') or {}
        assert restaurant['city']==city and restaurant['open'] is True and dish['available'] is True
        assert isinstance(dish.get('allergens'),list) and not (restricted|set(req.get('allergens',[]))) & set(dish['allergens'])
        if req.get('diet') in ('veg','jain'): assert dish['kind']=='veg'
        if req.get('diet')=='jain': assert dish.get('jain_friendly') is True
        if req.get('required_kind'): assert dish['kind']==req['required_kind']
        if slot.get('locked'): assert slot['dish_id']==did
        expected[did]+=slot['quantity']; subtotal+=dish['price_paise']*slot['quantity']; venues.add(restaurant['id'])
        if req.get('budget_paise') is not None: assert dish['price_paise']*slot['quantity']<=req['budget_paise']
    assert len(venues)==1 and subtotal <= (saved[0] if saved[0] is not None else budget*100)
    assert dict(expected)==state['cart']
    return assignments,slots


async def sdk_retry(base):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with httpx.AsyncClient(timeout=30) as http:
        bad=await http.post(base+'/mcp'); assert bad.status_code in (401,403)
        tokens=[]
        for _ in range(2):
            issued=await http.post(base+'/api/eval/token',json={'diet':'veg','allergens':['peanut'],'city':'Mysuru','budget':999})
            issued.raise_for_status(); tokens.append(issued.json()['token'])
    async with AsyncExitStack() as stack:
        sessions=[]
        for token in tokens:
            http=await stack.enter_async_context(httpx.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=30))
            read,write,_=await stack.enter_async_context(streamable_http_client(base+'/mcp',http_client=http))
            session=await stack.enter_async_context(ClientSession(read,write))
            sessions.append(session)
            await session.initialize()
        session,stranger=sessions
        assert {t.name for t in (await session.list_tools()).tools}=={'search_restaurants','get_menu','add_to_cart','view_cart','preview_order','place_order','track_order','cancel_order'}
        async def tool(client,name,args,expected='OK'):
            result=(await client.call_tool(name,args)).structuredContent
            assert result['status']==expected; return result['data']
        assert not (await tool(session,'view_cart',{}))['items']
        assert not (await tool(stranger,'view_cart',{}))['items']
        search=await tool(session,'search_restaurants',{})
        restaurant=next(r for r in search['restaurants'] if r['matching_dishes'])
        menu=await tool(session,'get_menu',{'restaurant_id':restaurant['id']})
        dish=next(d for d in menu['dishes'] if d['price_paise'] <= 99900)
        await tool(session,'add_to_cart',{'dish_id':dish['id']})
        assert not (await tool(stranger,'view_cart',{}))['items']
        preview=await tool(session,'preview_order',{}); args={'confirmation_id':preview['confirmation_id']}
        await tool(stranger,'place_order',args,'REJECTED')
        first=await tool(session,'place_order',args)
        retry=await tool(session,'place_order',args)
        assert first['order_id']==retry['order_id'] and retry['retry'] is True
        assert (await tool(session,'track_order',args))['order_id']==first['order_id']
        await tool(stranger,'track_order',args,'NOT_FOUND')
        assert (await tool(session,'cancel_order',{'order_id':first['order_id']}))['state']=='CANCELLED'
    return True


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True,help='New private directory outside project')
    parser.add_argument('--port',type=int,default=18883)
    parser.add_argument('--serve',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--database',type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if not 1024<=args.port<=65535: parser.error('Use an unprivileged port.')
    if args.serve:
        if args.database is None: parser.error('Database required.')
        serve(args.database,args.port); return
    output=args.output.absolute()
    if output.resolve().is_relative_to(ROOT): parser.error('Output must be outside the project.')
    os.umask(0o077); output.mkdir(mode=0o700)
    database=output/'catalog.sqlite3'; audit=output/'import-audit.json'
    command=[sys.executable,'-m','tools.import_catalog','--format','json',
        '--mapping','data/fixtures/independent_catalog/mapping.json','--restaurants','data/fixtures/independent_catalog/restaurants.json',
        '--dishes','data/fixtures/independent_catalog/dishes.json','--source','independent-synthetic-v1','--availability','strict',
        '--audit',str(audit),'--database',str(database)]
    subprocess.run(command,cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
    log=open(output/'server.log','x',encoding='utf-8')
    server=subprocess.Popen([sys.executable,'-m','tools.connected_flagship_acceptance','--serve','--output',str(output),
        '--database',str(database),'--port',str(args.port)],cwd=ROOT,stdout=log,stderr=log)
    base=f'http://127.0.0.1:{args.port}'; started=time.monotonic(); result={'classification':'connected HTTP/MCP; mocked Groq intent and deterministic workflow routing; synthetic data','checks':[]}
    def check(name): result['checks'].append(name)
    try:
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=45) as client:
            for _ in range(100):
                if server.poll() is not None: raise RuntimeError('Server could not start; inspect private server.log.')
                try:
                    response=client.get('/ready')
                    if response.status_code==200: break
                except httpx.TransportError: pass
                time.sleep(.1)
            else: raise RuntimeError('Server readiness timed out.')
            assert client.get('/api/catalog/source').json()['source']=='independent-synthetic-v1'
            def post(route,body=None):
                response=client.post('/api/genie/'+route,json=body or {}); response.raise_for_status(); return response.json()
            def chat(message,event):
                response=client.post('/api/genie/chat',json={'message':message}); response.raise_for_status()
                events=parse_events(response.text)
                if events.get('error'): raise RuntimeError('Chat returned an error event.')
                return events[event][0]
            session=post('session',{'diet':'nonveg','allergens':['peanut'],'city':'Mysuru','budget':999})
            assert session['provider']=='groq'
            with sqlite3.connect(database) as db: uid=db.execute("SELECT id FROM users WHERE city=? AND budget=?",('Mysuru',999)).fetchone()[0]
            with sqlite3.connect(database) as db:
                catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                jain=min((d for r in catalog if r['city']=='Mysuru' and r['open'] for d in r['dishes'] if d.get('jain_friendly') is True and d.get('available') is True and isinstance(d.get('allergens'),list) and 'peanut' not in d['allergens']),key=lambda d:(d['price_paise'],d['id']))
            review=chat('Plan three meals: vegetarian, Jain and two portions of an egg dish, under 900 total without peanuts. Lock the Jain meal to '+jain['name']+'.','meal_batch_review')
            assert db_state(database,uid)['intent'] is None
            assert post('meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK'
            state=db_state(database,uid); slots=state['intent'][1]['slots']
            assert len(slots)==3 and [s['quantity'] for s in slots]==[1,1,2]
            assert [s['requirements']['diet'] for s in slots]==['veg','jain','eggetarian'] and slots[2]['requirements']['required_kind']=='egg'
            check('reviewed_batch_persisted')
            chosen=slots[1]['dish_id']; assert slots[1]['locked'] and chosen
            allocation=chat('Find a complete basket for these meals.','meal_basket_review')
            assert allocation['orchestration_source']=='deterministic_workflow'
            assert allocation['status']=='FEASIBLE' and allocation['proposals'][0]['review']['verification']['status']=='VERIFIED'
            assert db_state(database,uid)['cart']=={}
            token=allocation['proposals'][0]['proposal_id']; assert post('proposals/apply',{'proposal_id':token})['status']=='OK'
            state=db_state(database,uid); original,slots=oracle(database,uid,state); assert state['orders']==0 and original['second']==chosen
            check('verified_allocation_and_cart')
            # A restored value still has a later revision and requires a new,
            # explicitly approved conversational review of the same choices.
            def reverse_price(dish_id):
                with sqlite3.connect(database) as db:
                    before=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                    generation,revision=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                    modified=json.loads(before)
                    next(d for r in modified for d in r['dishes'] if d['id']==dish_id)['price_paise']+=1
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(modified),))
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(before,))
                    after=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
                    assert after==(generation,revision+2)
                    result.setdefault('reversals',[]).append({'generation':generation,'before':revision,'after':after[1],'dish_id':dish_id})
            reverse_price(original['first'])
            assert client.get('/api/genie/meal-intent/allocation').json()['status']=='REQUIRES_REVALIDATION'
            assert post('proposals/apply',{'proposal_id':token})['status']=='REJECTED'
            assert db_state(database,uid)['cart']==state['cart']
            renewed=chat('Repair my basket.','meal_basket_review')
            assert renewed['orchestration_source']=='deterministic_workflow' and renewed['status']=='FEASIBLE'
            same=renewed['proposals'][0]; assert all(x['before']==x['after'] for x in same['review']['slot_impact'])
            assert db_state(database,uid)['cart']==state['cart']
            assert post('proposals/apply',{'proposal_id':same['proposal_id']})['status']=='OK'
            state=db_state(database,uid); original,slots=oracle(database,uid,state)
            check('conversational_reversal_renewal_preserves_all_assignments')
            # Disrupt one unlocked selected item, never shared with locked slots.
            target=original['first']; assert target not in (original['second'],original['third'])
            with sqlite3.connect(database) as db:
                catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                target_dish=next(d for r in catalog for d in r['dishes'] if d['id']==target); target_dish['available']=False
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            assert client.get('/api/genie/meal-intent/allocation').json()['status']=='REQUIRES_REVALIDATION'
            repair=chat('Please repair the meals after the unavailable item.','meal_basket_review')
            assert repair['orchestration_source']=='deterministic_workflow'
            assert repair['status']=='FEASIBLE'; proposal=repair['proposals'][0]; impact={x['slot_id']:x for x in proposal['review']['slot_impact']}
            assert impact['second']['before']==impact['second']['after']==chosen and impact['second']['locked']
            assert impact['third']['before']==impact['third']['after'] and impact['first']['after']!=target
            assert db_state(database,uid)['cart']==state['cart']
            replacement=impact['first']['after']
            reverse_price(replacement)
            assert post('proposals/apply',{'proposal_id':proposal['proposal_id']})['status']=='REJECTED'
            assert db_state(database,uid)['cart']==state['cart']
            repair=chat('Please repair the meals after the unavailable item.','meal_basket_review')
            assert repair['status']=='FEASIBLE'; proposal=repair['proposals'][0]
            impact={x['slot_id']:x for x in proposal['review']['slot_impact']}
            assert impact['second']['before']==impact['second']['after']==chosen and impact['second']['locked']
            assert impact['third']['before']==impact['third']['after'] and impact['first']['after']!=target
            assert db_state(database,uid)['cart']==state['cart']
            assert post('proposals/apply',{'proposal_id':proposal['proposal_id']})['status']=='OK'
            check('conversational_replacement_reversal_requires_new_approval')
            repaired=db_state(database,uid); oracle(database,uid,repaired)
            assert client.get('/api/genie/meal-intent/allocation').json()['status']=='CONSISTENT'
            check('reviewed_repair_and_reconciliation')
            preview=post('preview'); assert preview['status']=='OK'
            approval={'stage':'order','review_id':preview['preview']['review_id']}
            assert post('approve',approval)['status']=='OK'
            assert post('approve',approval)['status']=='REJECTED'
            assert db_state(database,uid)['orders']==1
            check('one_order_and_duplicate_approval_rejected')
        assert asyncio.run(sdk_retry(base)); check('official_mcp_sdk_and_idempotent_retry_separate_user')
        result['status']='PASS'; result['duration_seconds']=round(time.monotonic()-started,3)
    except Exception as error:
        result.update(status='FAIL',error_type=type(error).__name__)
        raise
    finally:
        server.terminate()
        try: server.wait(timeout=8)
        except subprocess.TimeoutExpired: server.kill(); server.wait()
        log.close()
        with open(output/'result.json','x',encoding='utf-8') as f: json.dump(result,f,indent=2)
    print(json.dumps(result,indent=2))

if __name__=='__main__': main()
