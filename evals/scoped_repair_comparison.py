"""Independent, small-space comparison of the bounded scoped repair planner.

The reference enumerator below does not call the production feasibility
verifier. These are synthetic planner-level cases, not connected acceptance.
"""
from collections import Counter
from copy import deepcopy
from itertools import product
from math import prod
from time import perf_counter
import argparse
import json
import statistics
from backend import allocation_verifier, planning


def fixture():
    def dish(key,price,jain,allergens):
        return {'id':key,'name':'Invented '+key,'price_paise':price,'kind':'veg',
                'jain_friendly':jain,'allergens':allergens,'available':True,
                'prep_minutes':10,'spice_level':2}
    return [{'id':'r1','name':'Synthetic one','city':'Testville','cuisine':'Indian',
             'open':True,'latitude':0,'longitude':0,'dishes':[
                 dish('a',26000,False,['milk']),dish('b',19000,True,[]),
                 dish('c',15000,False,['soy']),dish('d',21000,True,[])]},
            {'id':'r2','name':'Synthetic two','city':'Testville','cuisine':'Other',
             'open':True,'latitude':0,'longitude':0,'dishes':[dish('e',13000,True,[]),dish('f',24000,False,[])]}]


def independent_feasible(choice, slots, catalog, budget):
    index={d['id']:(r,d) for r in catalog for d in r['dishes']}
    subtotal=0; restaurant=None
    for slot,key in zip(slots,choice):
        if slot['locked'] and key!=slot['dish_id']: return False
        found=index.get(key)
        if not found: return False
        place,dish=found
        if place.get('open') is not True or place.get('city')!='Testville' or dish.get('available') is not True: return False
        if restaurant is not None and restaurant!=place['id']: return False
        restaurant=place['id']
        if dish.get('kind')!='veg' or type(dish.get('allergens')) is not list: return False
        req=slot['requirements']; forbidden={'peanut'} | set(req.get('allergens',[]))
        if forbidden.intersection(dish['allergens']): return False
        if req.get('diet')=='jain' and dish.get('jain_friendly') is not True: return False
        if req.get('required_kind') not in (None,'veg'): return False
        price=dish.get('price_paise')
        if type(price) is not int or price<0: return False
        amount=price*slot['quantity']; subtotal+=amount
        if req.get('budget_paise') is not None and amount>req['budget_paise']: return False
    return bool(slots) and sum(s['quantity'] for s in slots)<=20 and subtotal<=budget


def cases():
    # Every row modifies its own fresh catalog and slot definitions.
    return [
        ('shared budget',{'budget':49000}),
        ('scoped budget',{'slot_budget':16000}),
        ('scoped jain',{'diet':'jain'}),
        ('listed allergen',{'allergen':'milk'}),
        ('quantity increase',{'quantities':[2,1,1],'budget':90000}),
        ('quantity decrease',{'old_quantities':[2,1,1],'quantities':[1,1,1]}),
        ('item unavailable',{'unavailable':'a'}),
        ('restaurant unavailable',{'closed':'r1'}),
        ('price increase',{'price':('a',48000),'budget':70000}),
        ('locked conflict',{'locked':True,'slot_budget':10000}),
        ('simultaneous disruptions',{'diet':'jain','allergen':'soy','budget':61000,'unavailable':'a'}),
        ('missing allergen facts',{'unknown_allergens':True,'budget':60000}),
        ('no feasible budget',{'budget':1000}),
        ('two slots',{'count':2,'budget':45000}),
        ('four slots and larger pool',{'count':4,'budget':100000}),
        ('second restaurant only',{'closed':'r1','second_restaurant':True,'budget':100000}),
    ]


def run_case(name,spec):
    catalog=fixture(); index={d['id']:d for r in catalog for d in r['dishes']}
    if spec.get('closed'):
        next(r for r in catalog if r['id']==spec['closed'])['open']=False
    if spec.get('unavailable'): index[spec['unavailable']]['available']=False
    if spec.get('price'): index[spec['price'][0]]['price_paise']=spec['price'][1]
    if spec.get('unknown_allergens'): index['a']['allergens']=None; index['b']['allergens']=None
    count=spec.get('count',3); old_choice=['a','b','c','d'][:count]
    desired=(spec.get('quantities') or [1]*count)[:count]
    original_q=(spec.get('old_quantities') or [1]*count)[:count]
    slots=[{'id':f's{i}','quantity':desired[i],'locked':bool(spec.get('locked') and i==0),
            'dish_id':old_choice[i], 'requirements':{}} for i in range(count)]
    if spec.get('slot_budget') is not None: slots[0]['requirements']['budget_paise']=spec['slot_budget']
    if spec.get('diet'): slots[0]['requirements']['diet']=spec['diet']
    if spec.get('allergen'): slots[0]['requirements']['allergens']=[spec['allergen']]
    all_ids=['a','b','c','d']+(['e','f'] if spec.get('second_restaurant') else [])
    pools=[[slot['dish_id']] if slot['locked'] else all_ids[:] for slot in slots]
    budget=spec.get('budget',80000)
    original=dict(Counter({}))
    for dish,q in zip(old_choice,original_q): original[dish]=original.get(dish,0)+q
    original_subtotal=sum(index[dish]['price_paise']*q for dish,q in original.items())
    user={'id':1,'diet':'veg','allergens':['peanut'],'city':'Testville','budget':1000,
          'address':'','latitude':0,'longitude':0}
    conf={'version':0,'budget_paise':budget,'request_allergens':[],'request_diet':None,
          'max_eta_minutes':None,'per_item_budget_paise':None,'spice_required':False,
          'min_spice_level':None,'max_spice_level':None}
    def measure(choice,elapsed,checked,total):
        if choice is None: return {'verified_feasible':False,'violations':0,'seconds':elapsed,'checked':checked,'candidate_total':total}
        basket=Counter()
        for dish,q in zip(choice,desired): basket[dish]+=q
        prices={d['id']:d['price_paise'] for r in catalog for d in r['dishes']}
        subtotal=sum(prices[k]*q for k,q in basket.items())
        return {'verified_feasible':independent_feasible(choice,slots,catalog,budget),
                'violations':int(not independent_feasible(choice,slots,catalog,budget)),
                'preserved_quantities':sum(min(q,basket.get(k,0)) for k,q in original.items()),
                'preserved_assignments':sum(a==b for a,b in zip(choice,old_choice)),
                'changed_assignments':sum(a!=b for a,b in zip(choice,old_choice)),
                'subtotal_paise':subtotal,'listed_subtotal_change_paise':subtotal-original_subtotal,
                'choice':list(choice),'seconds':elapsed,'checked':checked,'candidate_total':total}
    started=perf_counter(); feasible=[]
    for choice in product(*pools):
        if independent_feasible(choice,slots,catalog,budget):
            m=measure(choice,0,0,0); feasible.append((choice,m))
    oracle_seconds=perf_counter()-started; total=prod(len(x) for x in pools)
    cheapest=min(feasible,key=lambda v:(v[1]['subtotal_paise'],v[0]))[0] if feasible else None
    preservation=min(feasible,key=lambda v:(-v[1]['preserved_quantities'],-v[1]['preserved_assignments'],v[1]['subtotal_paise'],v[0]))[0] if feasible else None
    kwargs={'original':original,'quantities':desired,'original_assignment':old_choice,
            'original_quantities':original_q,'slot_validator':lambda choice:allocation_verifier.verify(user,conf,catalog,slots,choice)}
    started=perf_counter(); old=planning.plan_basket(user,conf,catalog,deepcopy(pools),**kwargs); old_time=perf_counter()-started
    started=perf_counter(); new=planning.plan_basket(user,conf,catalog,deepcopy(pools),return_alternatives=True,
        return_pareto=True,max_frontier_options=1000,**kwargs); new_time=perf_counter()-started
    hybrid_results={}
    for label,hybrid,limit in (('hybrid_exact',True,1000),('bounded_prefix_10',False,10),('bounded_best_first_10',True,10)):
        started=perf_counter()
        candidate=planning.plan_basket(user,conf,catalog,deepcopy(pools),hybrid=hybrid,max_combinations=limit,
            return_alternatives=True,return_pareto=True,max_frontier_options=1000,**kwargs)
        elapsed=perf_counter()-started
        choice=candidate.get('slot_assignments') if candidate['status']=='FEASIBLE' else None
        hybrid_results[label]={**measure(choice,elapsed,candidate['checked'],total),
            'contract':candidate['solver_contract'],'pareto_status':candidate['pareto']['status'],
            'frontier':[x['slot_assignments'] for x in candidate['pareto']['alternatives']]}
    old_choice_result=old.get('slot_assignments') if old['status']=='FEASIBLE' else None
    new_choice_result=new.get('slot_assignments') if new['status']=='FEASIBLE' else None
    alternatives=[measure(x['slot_assignments'],0,new['checked'],total) for x in new.get('alternatives',[])]
    best_alternative=max(alternatives,key=lambda x:(x['preserved_quantities'],x['preserved_assignments'])) if alternatives else measure(None,0,new['checked'],total)
    best_alternative={**best_alternative,'seconds':new_time}
    def vector(record):
        return (-record['preserved_quantities'],-record['preserved_assignments'],
                record['changed_assignments'],record['subtotal_paise'])
    def dominates(a,b): return all(x<=y for x,y in zip(a,b)) and any(x<y for x,y in zip(a,b))
    reference_frontier={choice for choice,m in feasible if not any(dominates(vector(other),vector(m)) for _,other in feasible)}
    returned_frontier={tuple(option['slot_assignments']) for option in new['pareto']['alternatives']}
    compared=new['pareto']['status']=='COMPLETE_PARETO_FRONTIER_WITHIN_DECLARED_SPACE'
    return {'scenario':name,'slots':count,'budget_paise':budget,'candidate_combinations':total,
            'oracle_feasible_combinations':len(feasible), 'oracle_seconds':oracle_seconds,
            'cheapest':measure(cheapest,oracle_seconds,total,total),
            'preservation_exhaustive':measure(preservation,oracle_seconds,total,total),
            'previous_bounded':measure(old_choice_result,old_time,old['checked'],total),
            'scoped_bounded':measure(new_choice_result,new_time,new['checked'],total),
            'alternatives':alternatives,'best_preservation_alternative':best_alternative,'old_status':old['status'],'new_status':new['status'],
            'pareto_status':new['pareto']['status'],'pareto_reference_size':len(reference_frontier),
            'pareto_returned_size':len(returned_frontier),
            'pareto_exact_match':(returned_frontier==reference_frontier) if compared else None,
            'hybrid_results':hybrid_results,
            'hybrid_exact_frontier_match':({tuple(x) for x in hybrid_results['hybrid_exact']['frontier']}==reference_frontier
                if hybrid_results['hybrid_exact']['pareto_status'] in ('COMPLETE_PARETO_FRONTIER_WITHIN_DECLARED_SPACE','PROVEN_INFEASIBLE_WITHIN_DECLARED_SPACE') else None),
            'search_complete':new['search_complete']}


def run():
    results=[run_case(name,spec) for name,spec in cases()]
    summary={}
    for method in ('cheapest','preservation_exhaustive','previous_bounded','scoped_bounded','best_preservation_alternative'):
        records=[x[method] for x in results]; times=[r['seconds'] for r in records]
        summary[method]={'feasible':sum(r['verified_feasible'] for r in records),
            'violations':sum(r['violations'] for r in records),
            'preserved_quantities':sum(r.get('preserved_quantities',0) for r in records),
            'preserved_assignments':sum(r.get('preserved_assignments',0) for r in records),
            'changed_assignments':sum(r.get('changed_assignments',0) for r in records),
            'listed_subtotal_change_paise':sum(r.get('listed_subtotal_change_paise',0) for r in records),
            'median_seconds':statistics.median(times),'max_seconds':max(times)}
    comparisons={'ties':0,'losses':0,'wins':0}
    for case in results:
        if case['preservation_exhaustive']['verified_feasible']:
            delta=case['best_preservation_alternative'].get('preserved_quantities',0)-case['preservation_exhaustive']['preserved_quantities']
            comparisons['wins' if delta>0 else 'losses' if delta<0 else 'ties']+=1
    return {'classification':'independent synthetic planner-level evaluation; no connected acceptance',
            'limitations':'finite supplied pools; no timing or preference optimization; bounded methods share a solver',
            'summary':summary,'best_alternative_vs_exhaustive':comparisons,
            'complete_searches':sum(c['search_complete'] for c in results),
            'pareto_complete_compared':sum(c['pareto_exact_match'] is not None for c in results),
            'pareto_exact_matches':sum(c['pareto_exact_match'] is True for c in results),
            'checked_combinations':sum(c['scoped_bounded']['checked'] for c in results),
            'candidate_combinations':sum(c['candidate_combinations'] for c in results),'cases':results}


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--output',required=True); args=parser.parse_args()
    result=run()
    with open(args.output,'x') as stream: json.dump(result,stream,indent=2)
    print(json.dumps({'cases':len(result['cases']),'summary':result['summary'],'limitations':result['limitations']},indent=2))
