"""Bounded synthetic resource probe; not production or connected evidence."""
import json
import resource
import statistics
from copy import deepcopy
from time import perf_counter
from backend import allocation_verifier,planning
from evals.scoped_repair_comparison import fixture


def run():
    catalog=fixture()[:1]
    template=catalog[0]['dishes'][1]
    catalog[0]['dishes']=[{**deepcopy(template),'id':f'x{i:02}','price_paise':1000+i*300} for i in range(10)]
    user={'id':1,'diet':'veg','allergens':['peanut'],'city':'Testville','budget':1000,'address':'','latitude':0,'longitude':0}
    conf={'version':0,'budget_paise':100000,'request_allergens':[],'request_diet':None,'max_eta_minutes':None,
          'per_item_budget_paise':None,'spice_required':False,'min_spice_level':None,'max_spice_level':None}
    cases=[]
    for count,width in ((3,10),(4,8),(4,10)):
        slots=[{'id':f's{i}','quantity':1,'locked':False,'dish_id':None,'requirements':{}} for i in range(count)]
        pools=[[f'x{i:02}' for i in range(width)] for _ in slots]
        for hybrid in (False,True):
            durations=[]
            for _ in range(3):
                started=perf_counter()
                result=planning.plan_basket(user,conf,catalog,pools,hybrid=hybrid,
                    slot_validator=lambda choice:allocation_verifier.verify(user,conf,catalog,slots,choice))
                durations.append(perf_counter()-started)
            cases.append({'space':width**count,'mode':result['solver_contract']['solver_mode'],
                'status':result['status'],'median_seconds':statistics.median(durations),'max_seconds':max(durations),
                'contract':result['solver_contract']})
    return {'classification':'synthetic in-process resource probe',
            'limitations':'Shared production verifier; no Pareto output, independent frontier or connected execution; phase costs not separated.',
            'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'cases':cases}


if __name__=='__main__': print(json.dumps(run(),indent=2))
