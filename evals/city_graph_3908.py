"""Repeated synthetic service-path comparison for the bounded city graph.

This is not a production-scale, HTTP or independent domain benchmark. Full and
selective modes share the production verifier; all ranked rows are reverified.
"""
import copy
import json
import random
import resource
import statistics
import tempfile
import time
from pathlib import Path
from contextlib import closing
from backend import catalog_revision,commerce,recommendation_recomputation
from backend.dev_api import connect,initialize

ROOT=Path(__file__).resolve().parents[1]


def trial(size,scenario,seed):
    rng=random.Random(seed)
    with tempfile.TemporaryDirectory() as folder:
        db=str(Path(folder)/'catalog.sqlite')
        source=json.loads((ROOT/'data/fixtures/restaurants.json').read_text())['restaurants']
        restaurant=copy.deepcopy(source[0]);prototype=next(d for d in restaurant['dishes'] if d['id']=='d4')
        restaurant['dishes']=[{**copy.deepcopy(prototype),'id':f'item-{i:03d}','name':f'Fixture item {i}',
                               'price_paise':10000+i*20} for i in range(size)]
        initialize(db)
        with closing(connect(db)) as sql,sql:
            sql.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
            sql.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',1000)")
        commerce.setup(db,[restaurant],source='synthetic-benchmark')
        req={'quantity':1,'budget_paise':None,'diet':None,'allergens':[],'min_spice_level':None,'max_spice_level':None}
        session={'uid':1};recommendation_recomputation.city_recommendations(db,session,req)
        if scenario in ('local','global','pool','missing'):
            with closing(connect(db)) as sql,sql:
                sql.execute('BEGIN IMMEDIATE');menu=json.loads(sql.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
                if scenario in ('local','missing'):menu[0]['dishes'][rng.randrange(size)]['price_paise']+=1
                elif scenario=='global':
                    for dish in menu[0]['dishes']:dish['price_paise']+=1
                else:
                    menu[0]['dishes'].pop();menu[0]['dishes'].append({**copy.deepcopy(prototype),'id':'item-new','price_paise':9000})
                if scenario=='missing':sql.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(menu),))
                else:catalog_revision.replace_catalog(sql,menu)
        elif scenario=='requirement':req={**req,'quantity':2,'budget_paise':50000}
        modes=['full','conservative','selective'];rng.shuffle(modes);results={}
        for mode in modes:
            scoped=copy.deepcopy(session)
            if mode=='conservative':scoped.pop('city_recommendation_cache',None)
            start=time.perf_counter_ns()
            value=recommendation_recomputation.city_recommendations(db,scoped,req,force_full=mode=='full')
            elapsed=time.perf_counter_ns()-start
            results[mode]=(elapsed,value)
        ref=results['full'][1]
        for _,value in results.values():
            if (value['candidates'],value['ranking'])!=(ref['candidates'],ref['ranking']):raise AssertionError('Differential mismatch')
        return results


def main():
    repeats=7;warmups=2;out=[]
    for size in (5,10,20):
        for scenario in ('local','global','pool','requirement','missing'):
            data={x:[] for x in ('full','conservative','selective')};counts=[]
            for iteration in range(warmups+repeats):
                result=trial(size,scenario,3908000+iteration)
                if iteration<warmups:continue
                for mode,(elapsed,value) in result.items():data[mode].append(elapsed/1e6)
                counts.append(result['selective'][1]['execution'])
            metrics={mode:{'median_ms':round(statistics.median(values),4),
                           'min_ms':round(min(values),4),'max_ms':round(max(values),4),
                           'population_sd_ms':round(statistics.pstdev(values),4)} for mode,values in data.items()}
            out.append({'candidates':size,'scenario':scenario,'metrics':metrics,
                        'selective_recomputed':counts[0]['recomputed'],'selective_reused':counts[0]['reused'],
                        'final_verifications':counts[0]['final_verifications'],
                        'full_to_selective_ratio':round(metrics['full']['median_ms']/metrics['selective']['median_ms'],3),
                        'agreement':True})
    print(json.dumps({'scope':'synthetic city service path, no HTTP; maximum supported pool 20',
        'repeats':repeats,'warmups':warmups,'seed_base':3908000,'setup_and_mutation_excluded':True,
        'shared_domain_verifier':True,'max_process_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'cases':out},indent=2))


if __name__=='__main__':main()
