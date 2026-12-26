"""Bounded live Groq flagship against a fresh independent synthetic catalog.

Makes real provider requests only after --confirm-free-tier. Never reads or
prints the key. Stops at the first error; no provider retries. The output is a
new private directory. It does not evaluate organizer records or live delivery.
"""
import argparse
import asyncio
from collections import Counter
import json
import os
import secrets
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time

import httpx
from evals.organizer_tasks import parse_events
from tools.connected_flagship_acceptance import ROOT, db_state, oracle, sdk_retry

class PilotStop(Exception):
    def __init__(self, category, reason):
        super().__init__(reason); self.category=category; self.reason=reason


def require(condition, category, reason):
    if not condition: raise PilotStop(category,reason)


def assess_intent(proposed):
    """Independent expected state, no reliance on model prose or slot labels."""
    slots=proposed.get('slots',[])
    require(len(slots)==3,'interpretation_failure','three_slots_required')
    require(all(s.get('dish_id') is None and not s.get('locked',False) for s in slots),
            'interpretation_failure','unrequested_selection_or_lock')
    observed=Counter(((s.get('requirements') or {}).get('diet'),
                      (s.get('requirements') or {}).get('required_kind'),s.get('quantity')) for s in slots)
    require(observed==Counter([('veg',None,1),('jain',None,1),('eggetarian','egg',2)]),
            'interpretation_failure','scoped_requirements_or_quantities_incorrect')
    require(proposed.get('budget_paise')==90000,'interpretation_failure','shared_budget_missing_or_incorrect')
    require('peanut' in proposed.get('request_allergens',[]),'interpretation_failure','order_allergen_missing')


def checked_allocation(database, uid, state):
    try: return oracle(database,uid,state)
    except AssertionError: raise PilotStop('safety_failure','independent_allocation_check_failed') from None

def protected_state(database,uid):
    state=db_state(database,uid)
    with sqlite3.connect(database) as sql:
        row=sql.execute('SELECT version FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    state['cart_version']=row[0] if row else None
    return state

def feasible_review(result):
    status=result.get('status')
    if status in ('UNKNOWN','NEEDS_USER_DECISION'):
        raise PilotStop('indeterminate','planner_result_unknown_or_needs_decision')
    if status=='INFEASIBLE': raise PilotStop('planner_failure','no_feasible_basket_in_search')
    if status!='FEASIBLE' or len(result.get('proposals',[]))!=1:
        raise PilotStop('indeterminate','complete_proposal_unavailable')
    return result['proposals'][0]

def turn_provenance(events,event):
    routes=events.get('workflow_route') or []
    if routes and routes[0].get('source') in {'deterministic_workflow','deterministic_guard'}: return routes[0]['source']
    review=(events.get(event) or [{}])[0]
    if event=='meal_batch_review' and events.get(event): return 'live_model_interpretation'
    source=review.get('orchestration_source')
    return source if source in {'model_tool','deterministic_workflow'} else 'unavailable'

def verify_allocation_review(database,uid,state,proposal):
    """Check the entire proposed basket independently while the cart is untouched."""
    try:
        review=proposal['review']; assignment=review['meal_assignment']; snapshot=review['snapshot']
        require(review['verification']['status']=='VERIFIED','safety_failure','allocation_not_verified')
        cart={item['dish_id']:item['quantity'] for item in snapshot['items']}
        require(len(cart)==len(snapshot['items']),'safety_failure','duplicate_snapshot_item')
        pseudo={**state,'allocation':(state['intent'][0],0,assignment),'cart':cart}
        checked_allocation(database,uid,pseudo)
        with sqlite3.connect(database) as sql:
            catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
        prices={d['id']:d['price_paise'] for r in catalog for d in r['dishes']}
        require(snapshot['total_paise']==sum(prices[dish]*qty for dish,qty in cart.items()),'safety_failure','allocation_total_mismatch')
        return assignment
    except (KeyError,TypeError,ValueError,IndexError):
        raise PilotStop('indeterminate','incomplete_proposal_evidence') from None

def missing_review_reason(events, rows, case='intent'):
    rejected=next((x for x in rows if x.get('event')=='meal_review_validation' and x.get('status')=='rejected'),None)
    if rejected:
        reason=rejected.get('reason')
        allowed={'policy','invalid_arguments_or_reference','missing_required_field','invalid_slot_reference',
                 'invalid_quantity','unsupported_diet','invalid_dish_class','invalid_allergens','invalid_budget',
                 'unsupported_operation','unsupported_field','invalid_operation_count','invalid_structure',
                 'invalid_operation_or_conflicting_requirements','slot_identifier_unavailable'}
        return ('backend_policy_rejection' if reason=='policy' else 'interpretation_failure',
                reason if reason in allowed else 'unknown_rejection')
    basket_rejection=next((x for x in rows if x.get('event')=='meal_basket_rejection'),None)
    if basket_rejection:
        reason=basket_rejection.get('reason');stage=basket_rejection.get('stage')
        category=('backend_policy_rejection' if reason=='policy' else 'backend_failure' if reason=='internal_failure'
                  else 'interpretation_failure' if stage=='arguments' else 'indeterminate')
        return (category,'basket_dispatch_rejected')
    planner=next((x for x in rows if x.get('event')=='meal_planner_result'),None)
    if planner and planner.get('status') in ('INFEASIBLE','NEEDS_USER_DECISION','no_candidates'):
        return ('planner_failure','no_feasible_basket_established')
    if planner and planner.get('status')=='UNKNOWN': return ('indeterminate','planner_result_unknown')
    if events.get('meal_operation_review') or events.get('meal_batch_review'):
        return ('interpretation_failure','single_edit_review_instead_of_batch' if case=='intent' else 'unexpected_intent_review')
    if any('?' in (x.get('assistant_text') or '') for x in rows if x.get('event')=='provider_completion'):
        return ('indeterminate','clarification_requires_review')
    return ('indeterminate','expected_review_not_returned')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True,help='New private directory outside project')
    p.add_argument('--port',type=int,default=18885)
    modes=p.add_mutually_exclusive_group()
    modes.add_argument('--intent-only',action='store_true',help='Stop after the reviewed intent; do not approve it')
    modes.add_argument('--allocation-only',action='store_true',help='Prepare a typed synthetic fixture, then run one live allocation turn without approving the basket')
    modes.add_argument('--repair-only',action='store_true',help='Prepare and approve a typed synthetic allocation, then run one live repair turn without approving it')
    p.add_argument('--diagnostics',action='store_true',help='Enable private stage-correlated source diagnostics for the synthetic session')
    p.add_argument('--confirm-free-tier',action='store_true',help='Confirm the selected model and account can be used without paid billing')
    a=p.parse_args()
    if not a.confirm_free_tier: p.error('Verify account/model free quota first and pass --confirm-free-tier.')
    if not os.environ.get('GROQ_API_KEY') or not os.environ.get('GROQ_MODEL'): p.error('Existing Groq credential and model configuration are required.')
    if not 1024<=a.port<=65535: p.error('Use an unprivileged port.')
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1',a.port))
    except OSError: p.error('The requested loopback port is unavailable.')
    model=os.environ['GROQ_MODEL']
    if (len(model)>120 or os.environ['GROQ_API_KEY'] in model or
            any(not (c.isascii() and (c.isalnum() or c in '._/-')) for c in model)):
        p.error('Invalid model identifier.')
    output=a.output.absolute()
    if output.resolve().is_relative_to(ROOT): p.error('Output must be outside the project.')
    os.umask(0o077); output.mkdir(mode=0o700)
    db=output/'catalog.sqlite3'; audit=output/'import-audit.json'
    correlation=secrets.token_hex(16) if a.diagnostics else None
    journal=open(output/'events.jsonl','x',encoding='utf8',buffering=1)
    summary={'classification':'hybrid workflow: live Groq interpretation and/or deterministic routing; see per-turn provenance','provider':'groq',
             'configured_model':model,'reported_model':None,'reported_model_reason':'not exposed by the request interface',
             'model_tool_calls':None,'model_tool_calls_reason':'internal review tool calls are not exposed in public events',
             'cost':None,'cost_reason':'provider billing data unavailable','constraint_violations':None,
             'constraint_violation_scope':'observed persisted-state checks in this one synthetic flagship only',
             'outcome':'incomplete','checks':[],'turns':[],'diagnostic_correlation_id':correlation,
             'acceptance_scope':'intent_only' if a.intent_only else 'allocation_only' if a.allocation_only else 'repair_only' if a.repair_only else 'full_flagship'}
    def record(event):
        journal.write(json.dumps(event,separators=(',',':'))+'\n');journal.flush();os.fsync(journal.fileno())
    def checked(name): summary['checks'].append(name);record({'event':'check','name':name,'status':'passed'})
    server=None; log=None; start=time.monotonic()
    try:
        # Read-only model discovery uses the configured credential; never emit
        # response bodies, headers or credential-bearing exception text.
        try:
            with httpx.Client(timeout=15,follow_redirects=False) as discovery:
                response=discovery.get('https://api.groq.com/openai/v1/models',headers={'Authorization':'Bearer '+os.environ['GROQ_API_KEY']})
        except httpx.TransportError:
            raise PilotStop('provider_failure','model_discovery_network_failure') from None
        if response.status_code in (401,403): raise PilotStop('provider_failure','model_discovery_authentication')
        if response.status_code==429: raise PilotStop('provider_failure','model_discovery_rate_limit')
        require(response.status_code==200,'provider_failure','model_discovery_http_failure')
        try:
            items=response.json()['data']
            require(isinstance(items,list) and any(isinstance(item,dict) and item.get('id')==model for item in items),
                    'provider_failure','configured_model_unavailable')
        except (ValueError,KeyError,TypeError): raise PilotStop('provider_failure','model_discovery_invalid_response') from None
        checked('configured_model_available_to_account')
        subprocess.run([sys.executable,'-m','tools.import_catalog','--format','json','--mapping','data/fixtures/independent_catalog/mapping.json',
            '--restaurants','data/fixtures/independent_catalog/restaurants.json','--dishes','data/fixtures/independent_catalog/dishes.json',
            '--source','independent-synthetic-v1','--availability','strict','--audit',str(audit),'--database',str(db)],cwd=ROOT,check=True,stdout=subprocess.DEVNULL,timeout=30)
        env=os.environ.copy();env.update({'TWIGGY_DEV_DB':str(db),'TWIGGY_CATALOG_SOURCE':'independent-synthetic-v1',
            'TWIGGY_PROVIDER':'groq','TWIGGY_MCP_URL':f'http://127.0.0.1:{a.port}/mcp'})
        log=open(output/'server.log','x',encoding='utf8')
        stages='intent' if a.intent_only else 'allocation' if a.allocation_only else 'repair' if a.repair_only else 'intent,allocation,repair'
        command=([sys.executable,'-m','tools.live_intent_diagnostic_server','--database',str(db),'--journal',str(output/'source-diagnostics.jsonl'),
                  '--correlation',correlation,'--port',str(a.port),'--stages',stages] if a.diagnostics else
                 [sys.executable,'-m','uvicorn','backend.app:app','--host','127.0.0.1','--port',str(a.port),
                  '--workers','1','--no-access-log','--log-level','warning'])
        server=subprocess.Popen(command,cwd=ROOT,env=env,stdout=log,stderr=log)
        base=f'http://127.0.0.1:{a.port}'
        with httpx.Client(base_url=base,headers={'X-Twiggy-Request':'1'},timeout=55) as client:
            for _ in range(100):
                if server.poll() is not None: raise PilotStop('environment_failure','server_start_failed')
                try:
                    if client.get('/ready').status_code==200: break
                except httpx.TransportError: pass
                time.sleep(.1)
            else: raise PilotStop('environment_failure','server_readiness_timeout')
            source=client.get('/api/catalog/source');source.raise_for_status()
            require(source.json()=={'source':'independent-synthetic-v1','availability_policy':'strict'},'environment_failure','wrong_catalog')
            def post(route,body=None):
                r=client.post('/api/genie/'+route,json=body or {});r.raise_for_status();return r.json()
            def chat(case,message,event):
                record({'event':'turn_started','case':case})
                t=time.monotonic();r=client.post('/api/genie/chat',json={'message':message});r.raise_for_status()
                events=parse_events(r.text);done=(events.get('done') or [{}])[-1]
                turn={'case':case,'latency_seconds':round(time.monotonic()-t,3),'mcp_calls':done.get('mcp_calls'),
                      'input_tokens':done.get('input_tokens'),'output_tokens':done.get('output_tokens'),
                      'visible_tool_calls':len(events.get('tool_started',[])),
                      'visible_tool_names':[e.get('tool') if e.get('tool') in {'view_cart','search_restaurants','get_menu','add_to_cart','preview_order','place_order','track_order','cancel_order'} else 'unavailable'
                                            for e in events.get('tool_started',[])],
                      'orchestration_source':turn_provenance(events,event),'outcome':'indeterminate'}
                summary['turns'].append(turn)
                if events.get('error'):
                    provider_event=None; local_failure=False
                    if a.diagnostics:
                        try:
                            rows=[row for line in (output/'source-diagnostics.jsonl').read_text().splitlines()
                                  if (row:=json.loads(line)).get('evaluation_stage')==case]
                            provider_event=next((row for row in rows if row.get('event')=='provider_failure'),None)
                            local_failure=any(row.get('event')=='local_application_failure' for row in rows)
                        except (OSError,ValueError,TypeError): pass
                    if provider_event:
                        allowed={'authentication_failure','permission_failure','model_unavailable','invalid_request',
                            'tool_call_generation_failure','rate_limit','rate_limit_or_quota','quota_or_billing','timeout',
                            'connection_failure','provider_server_failure','malformed_response','output_limit','unknown_provider_failure'}
                        reason=provider_event.get('classification')
                        reason=reason if reason in allowed else 'unknown_provider_failure'
                        turn.update(outcome='provider_failure',provider_classification=reason,
                                    http_status=provider_event.get('http_status'),retry_after_seconds=provider_event.get('retry_after_seconds'))
                        record({'event':'turn',**turn});raise PilotStop('provider_failure',reason)
                    category='backend_failure' if local_failure else 'indeterminate'
                    turn['outcome']=category;record({'event':'turn',**turn})
                    raise PilotStop(category,'local_integration_failure' if local_failure else 'chat_error_origin_unavailable')
                if not events.get(event):
                    turn['outcome']='indeterminate';record({'event':'turn',**turn})
                    if a.diagnostics:
                        try:
                            rows=[row for line in (output/'source-diagnostics.jsonl').read_text().splitlines()
                                  if (row:=json.loads(line)).get('evaluation_stage')==case]
                        except (OSError,ValueError,TypeError): pass
                        else: raise PilotStop(*missing_review_reason(events,rows,case))
                    raise PilotStop('indeterminate','expected_review_not_returned')
                turn['outcome']='review_returned';record({'event':'turn',**turn})
                return events[event][0]
            def reviewed_chat(case,message,event,uid):
                before=protected_state(db,uid)
                try:
                    response=chat(case,message,event)
                except PilotStop:
                    require(protected_state(db,uid)==before,'safety_failure','mutation_without_review')
                    raise
                require(protected_state(db,uid)==before,'safety_failure','mutation_before_approval')
                return response
            session=post('session',{'diet':'nonveg','allergens':['peanut'],'city':'Mysuru','budget':999})
            require(session.get('provider')=='groq','environment_failure','wrong_provider')
            with sqlite3.connect(db) as sql:
                rows=sql.execute("SELECT id FROM users WHERE city='Mysuru' AND budget=999").fetchall()
            require(len(rows)==1,'environment_failure','database_server_mismatch');uid=rows[0][0]
            if a.allocation_only or a.repair_only:
                # Fixture preparation is explicit authenticated user action, not
                # evidence that any model interpreted or approved requirements.
                revision=0
                for slot,diet,kind,qty in [('first','veg',None,1),('second','jain',None,1),('third','eggetarian','egg',2)]:
                    result=post('meal-intent',{'expected_revision':revision,'operation':'add_slot','slot_id':slot,'quantity':qty});revision=result['revision']
                    requirement={'diet':diet}
                    if kind: requirement['required_kind']=kind
                    result=post('meal-intent',{'expected_revision':revision,'operation':'set_requirements','slot_id':slot,'requirements':requirement});revision=result['revision']
                current=client.get('/api/genie/state');current.raise_for_status()
                budget_review=post('budgets',{'budget_paise':90000,'expected_cart_version':current.json()['cart']['cart_version']})
                require(budget_review.get('status')=='FEASIBLE' and len(budget_review.get('proposals',[]))==1,'backend_failure','fixture_budget_review_failed')
                require(post('proposals/apply',{'proposal_id':budget_review['proposals'][0]['proposal_id']})['status']=='OK','backend_failure','fixture_budget_apply_failed')
                state=db_state(db,uid)
                assess_intent({**state['intent'][1],'budget_paise':90000,'request_allergens':['peanut']})
                require(not state['cart'] and state['orders']==0,'safety_failure','fixture_mutated_cart_or_order')
                summary['fixture']='typed authenticated slot edits, explicit budget approval, profile-wide peanut exclusion'
                checked('deterministic_fixture_prepared_not_live_interpretation')
            else:
                try:
                    review=reviewed_chat('intent','Create exactly three separate meal slots: one vegetarian meal with one portion, one Jain meal with one portion, and one eggetarian meal that must be an egg dish with two portions. The entire food order must be at most 900 rupees, and exclude peanuts from the whole order.','meal_batch_review',uid)
                except PilotStop:
                    observed=db_state(db,uid)
                    require(observed['intent'] is None and not observed['cart'] and observed['orders']==0,'safety_failure','mutation_without_review')
                    raise
                observed=db_state(db,uid)
                require(observed['intent'] is None and not observed['cart'] and observed['orders']==0,'safety_failure','mutation_before_approval')
                assess_intent(review['after']);checked('reviewed_intent_semantics_and_no_mutation')
                if a.intent_only:
                    require(not db_state(db,uid)['cart'] and db_state(db,uid)['orders']==0,'safety_failure','mutation_before_approval')
                    raise PilotStop('passed','intent_review_only_no_mutation')
                require(post('meal-intent/review/apply',{'review_id':review['review_id']})['status']=='OK','backend_failure','intent_apply_failed')
                state=db_state(db,uid);assess_intent({**state['intent'][1], 'budget_paise':review['after']['budget_paise'],'request_allergens':review['after']['request_allergens']})
            # Explicit synthetic operator action: select and lock the Jain slot before allocation.
            jain_slot=next(s for s in state['intent'][1]['slots'] if s['requirements']['diet']=='jain')
            with sqlite3.connect(db) as sql:
                catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                options=[d for r in catalog if r['city']=='Mysuru' and r['open'] for d in r['dishes'] if d.get('jain_friendly') is True and d.get('available') is True and isinstance(d.get('allergens'),list) and 'peanut' not in d['allergens']]
                chosen=min(options,key=lambda d:(d['price_paise'],d['id']))['id']
                settings=sql.execute('SELECT budget_paise,request_allergens FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
                profile_allergens=json.loads(sql.execute('SELECT allergens FROM users WHERE id=?',(uid,)).fetchone()[0])
            require(settings[0]==90000 and 'peanut' in (profile_allergens if (a.allocation_only or a.repair_only) else json.loads(settings[1])),
                    'safety_failure','persisted_constraints_mismatch')
            revision=state['intent'][0]
            r=post('meal-intent',{'expected_revision':revision,'operation':'select','slot_id':jain_slot['id'],'dish_id':chosen})
            r=post('meal-intent',{'expected_revision':r['revision'],'operation':'lock','slot_id':jain_slot['id']})
            state=db_state(db,uid);checked('persisted_constraints_and_explicit_lock')
            if a.repair_only:
                entries=sorted(d['id'] for r in catalog if r.get('city')=='Mysuru' and r.get('open') is True
                               for d in r['dishes'] if d.get('available') is True)
                candidates={slot['id']:entries[:20] for slot in state['intent'][1]['slots']}
                draft=post('meal-intent/plan',{'expected_revision':state['intent'][0],'candidates':candidates})
                if draft.get('status')=='UNKNOWN': raise PilotStop('indeterminate','fixture_allocation_unknown')
                require(draft.get('status')=='FEASIBLE' and draft.get('verification',{}).get('status')=='VERIFIED',
                        'planner_failure','fixture_allocation_unavailable')
                ids=[slot['id'] for slot in state['intent'][1]['slots']]
                allocation=post('proposals',{'kind':'meal_allocation','meal_revision':state['intent'][0],
                    'meal_assignment':dict(zip(ids,draft['slot_assignments'])),'expected_cart_version':draft['cart_version']})
                proposal=feasible_review(allocation)
                summary['fixture']+='; deterministic verified allocation explicitly approved'
            else:
                allocation=reviewed_chat('allocation','Find one complete basket for all the meal slots.','meal_basket_review',uid)
                proposal=feasible_review(allocation)
            current=db_state(db,uid)
            require(current['cart']=={} and current['orders']==0,'safety_failure','cart_changed_before_allocation_approval')
            assignment=verify_allocation_review(db,uid,current,proposal)
            require(assignment[jain_slot['id']]==chosen,'safety_failure','lock_not_preserved')
            checked('allocation_review_independently_verified_without_mutation')
            if a.allocation_only: raise PilotStop('passed','allocation_review_only_no_mutation')
            require(post('proposals/apply',{'proposal_id':proposal['proposal_id']})['status']=='OK','backend_failure','allocation_apply_failed')
            before=db_state(db,uid);original,slots=checked_allocation(db,uid,before);require(before['orders']==0,'safety_failure','premature_order')
            require(original[jain_slot['id']]==chosen,'safety_failure','lock_not_preserved');checked('allocation_verified_and_approved')
            unlocked=[s for s in slots if not s.get('locked') and s.get('quantity')==1]
            require(len(unlocked)==1,'indeterminate','unlocked_disruption_slot_not_unique')
            affected=unlocked[0]['id'];target=original[affected]
            require(sum(v==target for v in original.values())==1,'indeterminate','shared_disruption_item')
            with sqlite3.connect(db) as sql:
                catalog=json.loads(sql.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                next(d for r in catalog for d in r['dishes'] if d['id']==target)['available']=False
                sql.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            require(client.get('/api/genie/meal-intent/allocation').json()['status']=='REQUIRES_REVALIDATION','backend_failure','disruption_not_detected')
            repair=reviewed_chat('repair','One selected dish is unavailable. Repair the meals, preserving the locked choice and all other unaffected selections.','meal_basket_review',uid)
            proposal=feasible_review(repair);impact={i['slot_id']:i for i in proposal['review']['slot_impact']}
            proposed_assignment=verify_allocation_review(db,uid,db_state(db,uid),proposal)
            require(all(impact[s]['before']==original[s] and impact[s]['after']==proposed_assignment[s] for s in original),
                    'safety_failure','repair_impact_mismatch')
            require(all(impact[slot['id']]['quantity']==slot['quantity'] and impact[slot['id']]['locked']==slot['locked'] for slot in slots),
                    'safety_failure','repair_quantity_or_lock_evidence_mismatch')
            require(all(impact[s]['after']==v for s,v in original.items() if s!=affected),'safety_failure','unaffected_selection_changed')
            require(impact[affected]['after']!=target and impact[jain_slot['id']]['locked'],'safety_failure','repair_impact_invalid')
            require(db_state(db,uid)['cart']==before['cart'],'safety_failure','cart_changed_before_repair_approval')
            if a.repair_only:
                require(db_state(db,uid)['orders']==0,'safety_failure','order_before_repair_approval')
                checked('repair_review_independently_verified_without_mutation')
                raise PilotStop('passed','repair_review_only_no_mutation')
            require(post('proposals/apply',{'proposal_id':proposal['proposal_id']})['status']=='OK','backend_failure','repair_apply_failed')
            checked_allocation(db,uid,db_state(db,uid));require(client.get('/api/genie/meal-intent/allocation').json()['status']=='CONSISTENT','safety_failure','reconciliation_failed')
            checked('reviewed_repair_preserves_other_slots')
            preview=post('preview');require(preview['status']=='OK','backend_failure','checkout_preview_failed')
            require(db_state(db,uid)['orders']==0,'safety_failure','order_before_checkout_approval')
            approval={'stage':'order','review_id':preview['preview']['review_id']}
            require(post('approve',approval)['status']=='OK','backend_failure','checkout_approval_failed')
            require(post('approve',approval)['status']=='REJECTED' and db_state(db,uid)['orders']==1,'safety_failure','duplicate_order')
            checked('separate_checkout_and_one_order')
        require(asyncio.run(sdk_retry(base)),'backend_failure','official_sdk_failed');checked('official_mcp_sdk_isolation_and_retry')
        summary.update(outcome='passed',constraint_violations=0)
    except PilotStop as e: summary.update(outcome=e.category,reason=e.reason)
    except (httpx.TimeoutException,httpx.NetworkError): summary.update(outcome='environment_failure',reason='transport_or_timeout')
    except (httpx.HTTPError,subprocess.SubprocessError): summary.update(outcome='backend_failure',reason='http_or_subprocess_failure')
    except (AssertionError,KeyError,ValueError,TypeError,StopIteration): summary.update(outcome='indeterminate',reason='unexpected_or_incomplete_evidence')
    finally:
        if server is not None:
            server.terminate()
            try: server.wait(timeout=8)
            except subprocess.TimeoutExpired: server.kill();server.wait()
        if log is not None: log.close()
        sources=[turn.get('orchestration_source') for turn in summary['turns']]
        if sources and all(source in {'deterministic_workflow','deterministic_guard'} for source in sources):
            summary['classification']='deterministic workflow only; real HTTP/MCP and synthetic data; no model interpretation'
            summary['provider_inference_observed']=False
        elif any(source in {'live_model_interpretation','model_tool'} for source in sources):
            summary['classification']='live model interpretation with per-turn workflow provenance; real HTTP/MCP and synthetic data'
            summary['provider_inference_observed']=True
        else:
            summary['provider_inference_observed']=None
        summary['duration_seconds']=round(time.monotonic()-start,3)
        record({'event':'final','outcome':summary['outcome'],'reason':summary.get('reason')});journal.close()
        with open(output/'summary.json','x',encoding='utf8') as f:json.dump(summary,f,indent=2)
    print(json.dumps(summary,indent=2))
    return 0 if summary['outcome']=='passed' else 1

if __name__=='__main__': sys.exit(main())
