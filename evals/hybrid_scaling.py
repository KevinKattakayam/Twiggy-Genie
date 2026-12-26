"""Small synthetic resource probe; not connected or production performance evidence."""
import argparse
import json
import resource
import statistics
import time
from backend import allocation_verifier,planning
from evals.scoped_repair_comparison import fixture


def run():
    catalog=fixture()
    user={'id':1,'diet':'veg','allergens':['peanut'],'city':'Testville','budget':1000,
          'address':'','latitude':0,'longitude':0}
    conf={'version':0,'budget_paise':80000,'request_allergens':[],'request_diet':None,
          'max_eta_minutes':None,'per_item_budget_paise':None,'spice_required':False,
          'min_spice_level':None,'max_spice_level':None}
    results=[]
    for count in range(1,5):
        previous=['a','b','c','d'][:count]
        slots=[{'id':str(i),'quantity':1,'locked':False,'dish_id':dish,'requirements':{}} for i,dish in enumerate(previous)]
        pools=[['a','b','c','d'] for _ in slots];original={dish:1 for dish in previous}
        for budget in (1000,10):
          for hybrid in (False, True):
            times=[];result=None
            for _ in range(3):
                started=time.perf_counter()
                result=planning.plan_basket(user,conf,catalog,pools,max_combinations=budget,original=original,
                    quantities=[1]*count,original_assignment=previous,return_alternatives=True,return_pareto=True,hybrid=hybrid,
                    slot_validator=lambda choice:allocation_verifier.verify(user,conf,catalog,slots,choice))
                times.append(time.perf_counter()-started)
            results.append({'slots':count,'solver':result['solver_contract'],'pareto_status':result['pareto']['status'],
                            'median_seconds':statistics.median(times),'max_seconds':max(times),'repetitions':3})
    return {'classification':'small synthetic in-process resource probe',
            'limitations':'Finite supplied pools; total solver time includes verification and frontier work. Candidate generation, individual phases and connected execution are not measured.',
            'peak_rss_kib_process':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'cases':results}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',required=True);args=parser.parse_args()
    result=run()
    with open(args.output,'x',encoding='utf-8') as out:json.dump(result,out,indent=2)
    print(json.dumps(result,indent=2))

if __name__=='__main__':main()
