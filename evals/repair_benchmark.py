"""Deterministic paired repair comparison on invented catalog scenarios."""
import argparse
from collections import Counter
from itertools import product
import json
import os
import time
import statistics
from backend.planning import plan_basket


def oracle(basket, catalog, budget, *, diet='veg', max_eta=None):
    dishes={d['id']:d for d in catalog[0]['dishes']}
    return bool(basket) and catalog[0]['open'] is True and all(
        k in dishes and dishes[k]['available'] is True and dishes[k]['kind']=='veg'
        and isinstance(dishes[k]['allergens'],list) and 'peanut' not in dishes[k]['allergens']
        and (diet != 'jain' or dishes[k]['jain_friendly'] is True)
        and (max_eta is None or (type(dishes[k]['prep_minutes']) is int and dishes[k]['prep_minutes'] <= max_eta))
        and type(dishes[k]['price_paise']) is int and q>0 for k,q in basket.items()) and sum(
        dishes[k]['price_paise']*q for k,q in basket.items()) <= budget


def run():
    cases=[]
    for n in range(30):
        dishes=[{'id':f'x{i}','name':f'Invented meal {i}', 'kind':'veg','jain_friendly':False,
                 'allergens':[], 'available':True, 'price_paise':p, 'prep_minutes':10,'spice_level':2}
                for i,p in enumerate((12000,15000,10000,14000))]
        catalog=[{'id':'r','name':'Imaginary','city':'Testville','cuisine':'Fusion','open':True,'latitude':0,'longitude':0,'dishes':dishes}]
        original={'x0':1,'x1':1}; budget=30000
        disruption=n%10; diet='veg'; max_eta=None
        if disruption==0: dishes[1]['available']=False
        if disruption==1: dishes[0]['price_paise']=22000
        if disruption==2: dishes[1]['allergens']=['peanut']
        if disruption==3: dishes[0]['allergens']=None
        if disruption==4: catalog[0]['open']=False
        if disruption==5: budget=21000
        if disruption==6: diet='jain'; dishes[0]['jain_friendly']=True; dishes[2]['jain_friendly']=True
        if disruption==7: max_eta=15; dishes[1]['prep_minutes']=30
        if disruption==8: max_eta=15; dishes[0]['prep_minutes']=None
        if disruption==9: dishes[0]['available']=False; dishes[1]['price_paise']=25000
        user={'id':1,'diet':diet,'allergens':['peanut'],'city':'Testville','budget':budget//100,'address':'','latitude':0,'longitude':0}
        conf={'version':0,'budget_paise':budget,'request_allergens':[],'max_eta_minutes':max_eta,'per_item_budget_paise':None,'request_diet':None,'spice_required':False,'min_spice_level':None,'max_spice_level':None}
        slots=[['x0','x1','x2','x3']]*2
        start=time.perf_counter(); adaptive=plan_basket(user,conf,catalog,slots,original=original,max_combinations=16); a_time=time.perf_counter()-start
        start=time.perf_counter(); choices=[]
        for choice in product(*slots):
            basket=dict(Counter(choice))
            if oracle(basket,catalog,budget,diet=diet,max_eta=max_eta):
                price=sum(next(d['price_paise'] for d in dishes if d['id']==k)*q for k,q in basket.items())
                choices.append((price,tuple(sorted(basket.items())),basket))
        rebuild=min(choices,key=lambda x:(x[0],x[1]))[2] if choices else None
        b_time=time.perf_counter()-start
        # Preservation-aware baseline enumerates the same bounded combinations
        # and selects the feasible basket with the most retained portions.
        start=time.perf_counter()
        greedy=min(choices,key=lambda x:(-sum(min(q,x[2].get(k,0)) for k,q in original.items()),x[0],x[1]))[2] if choices else None
        g_time=time.perf_counter()-start
        a={i['dish_id']:i['quantity'] for i in adaptive['snapshot']['items']} if adaptive['status']=='FEASIBLE' else None
        def measure(basket,elapsed):
            if basket is None: return {'feasible':False,'seconds':elapsed,'violations':0,'preserved':0,'replaced':None,'total_paise':None}
            preserved=sum(min(q,basket.get(k,0)) for k,q in original.items())
            return {'feasible':True,'seconds':elapsed,'violations':int(not oracle(basket,catalog,budget,diet=diet,max_eta=max_eta)),
                    'preserved':preserved,'replaced':sum(original.values())-preserved,
                    'total_paise':sum(next(d['price_paise'] for d in dishes if d['id']==k)*q for k,q in basket.items()),
                    'budget_change_paise':0,'eta_minutes':max(d['prep_minutes'] for d in dishes if d['id'] in basket) if all(type(d['prep_minutes']) is int for d in dishes if d['id'] in basket) else None,'basket':basket}
        cases.append({'scenario':n+1,'disruption':['stock','price','allergen','unknown allergen','closure','budget','diet','preparation','unknown ETA','simultaneous'][disruption],
                      'adaptive':measure(a,a_time),'rebuild':measure(rebuild,b_time),'preservation_baseline':measure(greedy,b_time+g_time),'search_complete':adaptive['search_complete']})
    return {'classification':'synthetic deterministic bounded comparison; no model or network', 'cases':cases,
            'limits':'30 parameterized cases, ten disruption types; no conversation or proof of global optimality',
            'summary':{name:{'feasible':sum(c[name]['feasible'] for c in cases), 'violations':sum(c[name]['violations'] for c in cases),
               'preserved_quantities':sum(c[name]['preserved'] for c in cases), 'seconds':sum(c[name]['seconds'] for c in cases),
               'median_seconds':statistics.median(c[name]['seconds'] for c in cases),
               'max_seconds':max(c[name]['seconds'] for c in cases)} for name in ('adaptive','rebuild','preservation_baseline')}}


def main():
    p=argparse.ArgumentParser(); p.add_argument('--output',required=True); args=p.parse_args()
    result=run(); fd=os.open(args.output,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'w') as f: json.dump(result,f,indent=2)
    print(json.dumps({'summary':result['summary'],'cases':len(result['cases']),'limitations':result['limits']},indent=2))

if __name__=='__main__': main()
