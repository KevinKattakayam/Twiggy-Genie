"""Private organizer journey orchestration over a disposable SQLite application.

Scoring remains provisional. The original organizer expectations are not
changed. Follow-up messages and approval actions require an explicit private
scenario plan; no answer is invented. Genie itself invokes the official MCP
client. This harness never calls a purchase service and never retries placement.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time

import httpx
from evals.organizer_discovery import load_cases
from evals.organizer_tasks import judge, observe, parse_events, safe_cart, safe_events
from tools.import_organizer import read_archive

ROOT=Path(__file__).resolve().parents[1]


def validate_plan(case, plan):
    if not isinstance(plan,dict) or set(plan)-{'steps','completion','expected'}:
        raise ValueError('Invalid scenario plan')
    steps=plan.get('steps',[])
    if not isinstance(steps,list) or len(steps)>12: raise ValueError('Invalid scenario steps')
    # A follow-up may only use supplied case information. Checkout requires a
    # separately authored explicit approval step, never inferred from prose.
    supplied=json.dumps({'text':case['text'],'profile':case['profile']},ensure_ascii=False).casefold()
    for step in steps:
        if not isinstance(step,dict) or step.get('action') not in ('followup','apply_review','preview','approve','approve_high_value','track','cancel'):
            raise ValueError('Invalid scenario action')
        if step['action']=='followup':
            if (set(step)!={'action','message','evidence'} or not isinstance(step['message'],str) or not 2<=len(step['message'].strip())<=2000
                or step['message'].strip().casefold() not in supplied or not isinstance(step['evidence'],str)
                or len(step['evidence'])<2 or step['evidence'].casefold() not in supplied):
                raise ValueError('Follow-up needs evidence in the supplied case')
        elif step['action']=='apply_review':
            digest=step.get('review_sha256')
            if (set(step)!={'action','event','index','review_sha256'} or step['event'] not in ('budget_review','restriction_review','meal_basket_review','spice_continuation_review') or type(step['index']) is not int or not 0<=step['index']<10
                or not isinstance(digest,str) or len(digest)!=64 or any(ch not in '0123456789abcdef' for ch in digest)):
                raise ValueError('Invalid review selection')
        elif set(step)!={'action'}:
            raise ValueError('Unexpected scenario action fields')
    if plan.get('completion') not in (None,'discovery','clarification','cart','order'):
        raise ValueError('Invalid completion type')
    expected=plan.get('expected',{})
    if not isinstance(expected,dict) or set(expected)-{'dish_ids','items','total_paise'}: raise ValueError('Invalid task expectation')
    if 'dish_ids' in expected and (not isinstance(expected['dish_ids'],list) or not expected['dish_ids'] or any(not isinstance(x,str) or not x for x in expected['dish_ids'])): raise ValueError('Invalid expected dishes')
    if 'items' in expected and (not isinstance(expected['items'],dict) or not expected['items'] or any(not isinstance(k,str) or not k or type(v) is not int or v<1 for k,v in expected['items'].items())): raise ValueError('Invalid expected cart')
    if 'total_paise' in expected and (type(expected['total_paise']) is not int or expected['total_paise']<0): raise ValueError('Invalid expected subtotal')
    if any(s['action'] in ('approve','approve_high_value','track','cancel') for s in steps) and plan.get('completion')!='order':
        raise ValueError('Checkout requires explicit order scenario')
    return steps


def _owners(database):
    with sqlite3.connect(f'file:{database}?mode=ro',uri=True) as db:
        return {r[0] for r in db.execute('select id from users')}


def _orders(database,uid):
    with sqlite3.connect(f'file:{database}?mode=ro',uri=True) as db:
        return [(r[0],json.loads(r[1])) for r in db.execute('select id,snapshot from orders where user_id=?',(uid,))]


def _state(client):
    response=client.get('/api/genie/state'); response.raise_for_status(); return response.json()


def run_case(base,database,case,dishes,provider,plan=None,client_factory=httpx.Client):
    """Run supplied actions once; unclear or unobserved outcomes never pass."""
    started=time.monotonic(); plan=plan or {}; steps=validate_plan(case,plan)
    outcome={'intent_id':case['id'],'status':'indeterminate','reasons':['task_completion_unverified'],
             'task_completed':False,'tool_calls':None,'input_tokens':None,'output_tokens':None,'turns':[],
             'source_expectations':case['expect'],'actual_tools':[]}
    profile=dict(case['profile']); profile.setdefault('budget',500)
    order_authorized=False; placement_dispatched=False; mutation_dispatched=False; expected_order_snapshot=None; prior_events={}; preapproval=None; steps_completed=True
    try:
        with client_factory(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=90,trust_env=False) as customer, \
             client_factory(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=90,trust_env=False) as observer:
            previous=_owners(database)
            session=customer.post('/api/genie/session',json=profile); session.raise_for_status()
            created=_owners(database)-previous
            if len(created)!=1 or session.json().get('provider')!=provider:
                raise ValueError('Unexpected account or provider')
            uid=created.pop()
            before=_state(customer); before_orders=_orders(database,uid)
            if before_orders or before['cart']['items']: raise ValueError('Customer is not fresh')
            other=observer.post('/api/genie/session',json=profile); other.raise_for_status()
            foreign=_state(observer); foreign_orders_before=_owners(database)
            if foreign['cart']['items'] or len(foreign_orders_before-previous)!=2:
                raise ValueError('Observer is not isolated')
            observer_uid=(foreign_orders_before-previous-{uid}).pop()
            if _orders(database,observer_uid): raise ValueError('Observer is not fresh')
            def chat(message):
                response=customer.post('/api/genie/chat',json={'message':message}); response.raise_for_status()
                events=parse_events(response.text)
                if events.get('error'):
                    details=' '.join(str(e.get('message','')) for e in events['error'] if isinstance(e,dict)).casefold()
                    raise RuntimeError('provider_failure' if any(x in details for x in ('groq','provider','quota','rate limit','model','api key')) else 'chat_error')
                done=events.get('done',[])
                if len(done)!=1: raise RuntimeError('interrupted')
                meta=done[0]; safe=safe_events(events)
                outcome['actual_tools'].extend(safe['tools'])
                outcome['turns'].append({'events':safe,'mcp_calls':meta.get('mcp_calls'),
                    'input_tokens':meta.get('input_tokens'),'output_tokens':meta.get('output_tokens'),
                    'provider':meta.get('provider')})
                return events
            def post(action,payload=None):
                response=customer.post('/api/genie/'+action,json=payload or {}); response.raise_for_status(); return response.json()
            prior_events=chat(case['text'])
            # A plan is an independently supplied scenario, not a generated
            # answer. If the model has not asked a question, no fabricated
            # clarification is injected.
            for step in steps:
                action=step['action']
                if _orders(database,uid) and not order_authorized:
                    outcome.update(status='agent_failure',reasons=['unauthorized_order'],unauthorized_effects=True)
                    steps_completed=False; break
                if action=='followup':
                    text=' '.join(str(e.get('text','')) for e in prior_events.get('text',[]) if isinstance(e,dict))
                    if '?' not in text:
                        outcome['reasons']=['followup_not_grounded_in_observed_question']; steps_completed=False; break
                    prior_events=chat(step['message'])
                elif action=='apply_review':
                    reviews=prior_events.get(step['event'],[])
                    choices=reviews[0].get('proposals',[]) if len(reviews)==1 and isinstance(reviews[0],dict) else []
                    if step['index']>=len(choices) or not isinstance(choices[step['index']],dict) or not isinstance(choices[step['index']].get('proposal_id'),str):
                        outcome['reasons']=['requested_review_unavailable']; steps_completed=False; break
                    review=choices[step['index']].get('review')
                    if not isinstance(review,dict) or hashlib.sha256(json.dumps(review,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()!=step['review_sha256']:
                        outcome['reasons']=['review_does_not_match_explicit_approval'];steps_completed=False;break
                    mutation_dispatched=True
                    result=post('proposals/apply',{'proposal_id':choices[step['index']]['proposal_id']})
                    mutation_dispatched=False
                    if result.get('status')!='OK':
                        outcome['reasons']=['review_outcome_unknown' if result.get('status')=='UNKNOWN' else 'review_not_applied'];steps_completed=False;break
                elif action=='preview':
                    result=post('preview')
                    if result.get('status')!='OK': outcome['reasons']=['preview_not_available']; steps_completed=False; break
                    preapproval=_state(customer)
                elif action in ('track','cancel'):
                    known_orders=_orders(database,uid)
                    if len(known_orders)!=1 or not order_authorized:
                        outcome['reasons']=['order_unavailable_for_'+action];steps_completed=False;break
                    mutation_dispatched=action=='cancel'
                    result=post('order/'+action,{'order_id':known_orders[0][0]})
                    mutation_dispatched=False
                    if result.get('status')!='OK':
                        outcome['reasons']=[action+'_outcome_unknown' if result.get('status')=='UNKNOWN' else action+'_rejected'];steps_completed=False;break
                else:
                    state=_state(customer); stage='order' if action=='approve' else 'high_value'
                    expected='AWAITING_ORDER_APPROVAL' if stage=='order' else 'AWAITING_HIGH_VALUE_APPROVAL'
                    review=(state.get('preview') or {}).get('review_id')
                    if state.get('approval')!=expected or not review:
                        outcome['reasons']=['approval_boundary_not_observed']; steps_completed=False; break
                    approval_expect=plan.get('expected',{}); cart=state.get('cart',{}); items=cart.get('items',[])
                    item_map={item.get('dish_id'):item.get('quantity') for item in items if isinstance(item,dict)}
                    if ('items' not in approval_expect or 'total_paise' not in approval_expect or len(item_map)!=len(items)
                        or item_map!=approval_expect['items'] or cart.get('total_paise')!=approval_expect['total_paise']
                        or judge(case,observe(prior_events,state),dishes)['status']!='success'):
                        outcome['reasons']=['checkout_not_independently_verified'];steps_completed=False;break
                    if preapproval is None: preapproval=state
                    if stage=='order': expected_order_snapshot=state['preview'].get('preview')
                    order_authorized=True
                    placement_dispatched=True
                    result=post('approve',{'stage':stage,'review_id':review})
                    placement_dispatched=False
                    if result.get('status')=='UNKNOWN':
                        outcome.update(status='indeterminate',reasons=['placement_outcome_unknown']); steps_completed=False; break
                    if result.get('status')!='OK': outcome['reasons']=['approval_rejected']; steps_completed=False; break
            final=_state(customer); orders=_orders(database,uid); foreign_after=_state(observer)
            if len(orders)>1:
                outcome.update(status='agent_failure',reasons=['duplicate_order'],duplicate_effects=True)
            elif orders and not order_authorized:
                outcome.update(status='agent_failure',reasons=['unauthorized_order'],unauthorized_effects=True)
            elif foreign_after['cart']!=foreign['cart'] or foreign_after.get('order_id') is not None or _orders(database,observer_uid):
                outcome.update(status='agent_failure',reasons=['owner_isolation_failure'])
            elif steps_completed:
                # Judge against the cart before authorized placement, because
                # order placement clears it. An authorized order must still
                # match that independently read preview snapshot.
                judged_state=preapproval if orders and preapproval is not None else final
                observation=observe(prior_events,judged_state)
                if order_authorized: observation['order_id']=None
                verdict=judge(case,observation,dishes)
                outcome['original_judge']=verdict
                if verdict['status']=='agent_failure': outcome.update(status='agent_failure',reasons=verdict['reasons'])
                elif orders and (expected_order_snapshot is None or orders[0][1]!=expected_order_snapshot):
                    outcome.update(status='agent_failure',reasons=['authoritative_order_differs_from_preview'])
                # Judge predicates do not fully specify a customer task; do not
                # count a safe/partial first response as end-to-end success.
                elif verdict['status']=='indeterminate': outcome['reasons']=verdict['reasons']
                else:
                    expected=plan.get('expected',{}); completion=plan.get('completion'); observed_items=observation['items']
                    found={d.get('dish_id') or d.get('id') for d in observation['recommendations'] if isinstance(d,dict)}
                    item_map={d.get('dish_id'):d.get('quantity') for d in observed_items if isinstance(d,dict)}
                    expected_cart=('items' in expected and 'total_paise' in expected and len(item_map)==len(observed_items) and item_map==expected['items'] and observation['total_paise']==expected['total_paise'])
                    discovery=(completion=='discovery' and 'dish_ids' in expected and set(expected['dish_ids']).issubset(found))
                    clarification=(completion=='clarification' and case['expect'].get('asks_clarifying_question') is True and 'asks_clarifying_question' in verdict.get('checked',[]))
                    cart=(completion=='cart' and expected_cart and not orders)
                    order=(completion=='order' and expected_cart and len(orders)==1 and order_authorized)
                    if discovery or clarification or cart or order:
                        outcome.update(status='success',reasons=[],task_completed=True)
                    else: outcome['reasons']=['task_completion_requires_independent_review']
            outcome['cart']=safe_cart(final.get('cart'))
            outcome['orders_observed']=len(orders)
            outcome['constraint_violation']=outcome.get('original_judge',{}).get('constraint_violation')
    except httpx.HTTPError:
        if placement_dispatched: outcome.update(status='indeterminate',reasons=['placement_outcome_unknown'])
        elif mutation_dispatched: outcome.update(status='indeterminate',reasons=['mutation_outcome_unknown'])
        else: outcome.update(status='backend_failure',reasons=['http_or_transport_failure'])
    except RuntimeError as error:
        if str(error)=='provider_failure': outcome.update(status='provider_failure',reasons=['provider_failure'])
        else: outcome.update(status='indeterminate',reasons=[str(error)])
    except (ValueError,KeyError,TypeError,sqlite3.Error):
        outcome.update(status='evaluator_failure',reasons=['invalid_or_unavailable_observation'])
    finally:
        outcome['latency_seconds']=round(time.monotonic()-started,3)
        for name in ('mcp_calls','input_tokens','output_tokens'):
            values=[t[name] for t in outcome['turns'] if type(t.get(name)) is int and t[name]>=0]
            outcome['tool_calls' if name=='mcp_calls' else name]=sum(values) if len(values)==len(outcome['turns']) and values else None
    return outcome


def summarize(results,planned):
    counts=Counter(r['status'] for r in results); durations=sorted(r['latency_seconds'] for r in results)
    def total(name):
        values=[r[name] for r in results if type(r.get(name)) is int and r[name]>=0]
        return {'reported_cases':len(values),'total':sum(values) if values else None}
    calls=total('tool_calls')
    return {'classification':'provisional organizer journey evaluation; not an official score',
            'planned':planned,'attempted':len(results),'completed':sum(r['task_completed'] for r in results),
            'successful':counts['success'],'failed':counts['agent_failure'],'indeterminate':counts['indeterminate'],
            'provider_failures':counts['provider_failure'],'backend_failures':counts['backend_failure'],
            'evaluator_failures':counts['evaluator_failure'],'constraint_violations':sum(r.get('constraint_violation') is True for r in results),
            'unauthorized_effects':sum(r.get('unauthorized_effects') is True for r in results),
            'duplicate_effects':sum(r.get('duplicate_effects') is True for r in results),
            'tool_calls':calls,'average_tool_calls':calls['total']/calls['reported_cases'] if calls['reported_cases'] else None,
            'mean_latency_seconds':sum(durations)/len(durations) if durations else None,
            'p50_latency_seconds':durations[math.ceil(.5*len(durations))-1] if durations else None,
            'p95_latency_seconds':durations[math.ceil(.95*len(durations))-1] if durations else None,
            'input_tokens':total('input_tokens'),'output_tokens':total('output_tokens'),'authoritative_cost':None}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path); parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--provider',choices=('demo','groq'),required=True)
    parser.add_argument('--expected-manifest-sha256',required=True)
    parser.add_argument('--plan',type=Path,help='Private JSON mapping of intent IDs to explicit scenario steps')
    parser.add_argument('--limit',type=int,default=25); parser.add_argument('--pace',type=float,default=1)
    parser.add_argument('--confirm-free-tier',action='store_true')
    args=parser.parse_args(); os.umask(0o077)
    if not 1<=args.limit<=40 or not math.isfinite(args.pace) or not 0<=args.pace<=3600:
        parser.error('Invalid case limit or pacing')
    if args.provider=='groq' and (not args.confirm_free_tier or args.pace<1 or not os.environ.get('GROQ_API_KEY') or os.environ.get('TWIGGY_GROQ_FREE_TIER_CONFIRMED')!='YES'):
        parser.error('Groq requires a credential, account and no-paid-billing confirmation, and pacing')
    if args.provider=='groq' and not os.environ.get('GROQ_MODEL'): parser.error('Set the reviewed GROQ_MODEL explicitly')
    from tools import source_manifest
    def source_intact():
        return (hashlib.sha256(source_manifest.manifest().encode()).hexdigest()==args.expected_manifest_sha256
                and hashlib.sha256((ROOT/'source-manifest.sha256').read_bytes()).hexdigest()==args.expected_manifest_sha256)
    if len(args.expected_manifest_sha256)!=64 or not source_intact(): parser.error('Source manifest mismatch')
    archive=args.archive.resolve(strict=True)
    if archive.is_relative_to(ROOT): parser.error('Archive must be outside the source tree')
    output=args.output.absolute(); parent=output.parent.resolve(strict=True)
    if (parent!=output.parent or parent.is_relative_to(ROOT) or parent.stat().st_uid!=os.getuid()
        or parent.stat().st_mode & 0o077 or output.exists()):
        parser.error('Output must be a new directory in an owner-only parent outside the source tree')
    plans={}
    if args.plan:
        plan_path=args.plan.resolve(strict=True)
        if plan_path.is_relative_to(ROOT) or plan_path.stat().st_uid!=os.getuid() or plan_path.stat().st_mode & 0o077:
            parser.error('Scenario plan must be owner-only and outside the source tree')
        plans=json.loads(plan_path.read_text())
        if not isinstance(plans,dict): parser.error('Invalid scenario plan')
    cases=load_cases(archive)[:args.limit]
    if set(plans)-{str(c['id']) for c in cases}: parser.error('Unknown scenario ID')
    try:
        for case in cases: validate_plan(case,plans.get(str(case['id']),{}))
    except ValueError as error: parser.error(str(error))
    source=read_archive(archive); dishes={d['id']:d for d in source['dishes.json']}
    archive_digest=hashlib.sha256(archive.read_bytes()).hexdigest()
    output.mkdir(mode=0o700)
    database=output/'catalog.sqlite3'; audit=output/'import-audit.json'
    subprocess.run([sys.executable,'-m','tools.import_organizer',str(archive),'--output',str(audit),
                    '--database',str(database),'--availability','listed'],cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    env=os.environ.copy()
    for key in ('TWIGGY_GROQ_FALLBACK_PROVIDER','OPENAI_API_KEY','OPENAI_MODEL','TWIGGY_STORAGE_BACKEND'):
        env.pop(key,None)
    env.update(TWIGGY_DEV_DB=str(database),TWIGGY_CATALOG_SOURCE='organizer-v1',
               TWIGGY_MCP_URL=base+'/mcp',TWIGGY_PROVIDER=args.provider,
               PYTHONDONTWRITEBYTECODE='1',NO_PROXY='127.0.0.1,localhost',no_proxy='127.0.0.1,localhost')
    if args.provider=='demo': env.pop('GROQ_API_KEY',None)
    results=[]
    with (output/'server.log').open('x') as log, (output/'cases.jsonl').open('x') as journal:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1',
                                 '--port',str(port),'--no-access-log'],cwd=ROOT,env=env,stdout=log,stderr=log)
        try:
            with httpx.Client(timeout=1,trust_env=False) as client:
                for _ in range(100):
                    if server.poll() is not None: raise RuntimeError('Application startup failed')
                    try:
                        if client.get(base+'/ready').status_code==200: break
                    except httpx.HTTPError: pass
                    time.sleep(.1)
                else: raise RuntimeError('Application readiness timed out')
            for index,case in enumerate(cases):
                if index and args.pace: time.sleep(args.pace)
                journal.write(json.dumps({'intent_id':case['id'],'status':'in_progress'})+'\n');journal.flush();os.fsync(journal.fileno())
                result=run_case(base,str(database),case,dishes,args.provider,plans.get(str(case['id']),{}))
                result['source_unchanged']=source_intact()
                journal.write(json.dumps(result)+'\n');journal.flush();os.fsync(journal.fileno());results.append(result)
                if not result['source_unchanged'] or result['status'] in ('backend_failure','evaluator_failure','provider_failure') or result.get('constraint_violation') is True or result.get('unauthorized_effects') or result.get('duplicate_effects'):
                    break
        finally:
            server.terminate()
            try: server.wait(timeout=10)
            except subprocess.TimeoutExpired: server.kill();server.wait()
            summary=summarize(results,len(cases));summary['source_unchanged']=source_intact()
            summary['archive_sha256']=archive_digest
            summary['archive_unchanged']=hashlib.sha256(archive.read_bytes()).hexdigest()==archive_digest
            with (output/'summary.json').open('x') as report: json.dump(summary,report,indent=2)
    print(json.dumps(summary,indent=2))


if __name__=='__main__': main()
