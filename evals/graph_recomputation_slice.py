"""Compare graph-selected decisions with independent synthetic recomputation.

This checks the current meal-assignment/basket graph slice only. It does not
model recommendation records, real approval tokens or selective authorization.
"""
from copy import deepcopy
from time import perf_counter
import argparse
import json
from backend import intent_graph
from evals.scoped_repair_comparison import fixture, independent_feasible


def decisions(state):
    """Recompute every modeled decision without using graph traversal."""
    slots=state['slots']; choices=state['assignment']; catalog=state['catalog']
    result={'assignment:'+slot['id']:independent_feasible([choices[slot['id']]],[slot],catalog,1_000_000_000)
            for slot in slots}
    basket=independent_feasible([choices[s['id']] for s in slots],slots,catalog,state['budget'])
    result['basket']=basket; result['checkout']=basket
    return result


def run():
    slots=[{'id':key,'quantity':1,'locked':False,'dish_id':dish,'requirements':{}}
           for key,dish in [('first','a'),('second','b'),('third','c')]]
    base={'slots':slots,'assignment':{'first':'a','second':'b','third':'c'},
          'catalog':fixture(),'budget':80000}
    graph=intent_graph.build(1,4,7,slots,base['assignment']); before=decisions(base)
    scenarios=[]
    for name in ('shared_budget','scoped_budget','diet','allergen','quantity','lock',
                 'price','availability','simultaneous','requirement_change_without_validity_change','unknown_fact'):
        state=deepcopy(base); first=state['slots'][0]; dishes=state['catalog'][0]['dishes']; changed=[]
        if name=='shared_budget': state['budget']=55000; changed=['order']
        elif name=='scoped_budget': first['requirements']['budget_paise']=20000; changed=['requirement:first']
        elif name=='diet': first['requirements']['diet']='jain'; changed=['requirement:first']
        elif name=='allergen': first['requirements']['allergens']=['milk']; changed=['requirement:first']
        elif name=='quantity': first['quantity']=2; changed=['slot:first']
        elif name=='lock': first['locked']=True; changed=['lock:first']
        elif name=='price': dishes[0]['price_paise']=50000; changed=['catalog:a']
        elif name=='availability': dishes[0]['available']=False; changed=['catalog:a']
        elif name=='simultaneous':
            first['requirements']['diet']='jain'; dishes[1]['available']=False
            changed=['requirement:first','catalog:b']
        elif name=='requirement_change_without_validity_change': first['requirements']['diet']='veg'; changed=['requirement:first']
        elif name=='unknown_fact': dishes[0]['allergens']=None; changed=['catalog:a']
        started=perf_counter(); actual=decisions(state); full_seconds=perf_counter()-started
        started=perf_counter(); affected=set(intent_graph.affected(graph,changed,owner=1,meal_revision=4,cart_version=7)); graph_seconds=perf_counter()-started
        modeled=set(actual); selected=affected & modeled
        changed_validity={key for key in modeled if actual[key]!=before[key]}
        scenarios.append({'scenario':name,'total_decisions':len(modeled),'selected_for_revalidation':len(selected),
                          'independently_recomputed':len(actual),'validity_changed':len(changed_validity),
                          'unchanged_after_revalidation':len(selected-changed_validity),
                          'missed_changed_decisions':sorted(changed_validity-selected),
                          'graph_seconds':graph_seconds,'full_seconds':full_seconds})
    return {'scope':'synthetic assignment, basket and checkout-guard graph nodes only',
            'limitations':'not real proposal or approval decisions; unknown facts treated as not verified; no selective invalidation',
            'scenarios':scenarios,
            'missed_changed_decisions':sum(len(s['missed_changed_decisions']) for s in scenarios),
            'total_selected':sum(s['selected_for_revalidation'] for s in scenarios),
            'total_recomputed':sum(s['independently_recomputed'] for s in scenarios)}


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--output',required=True); args=parser.parse_args()
    result=run()
    with open(args.output,'x') as stream: json.dump(result,stream,indent=2)
    print(json.dumps(result,indent=2))
