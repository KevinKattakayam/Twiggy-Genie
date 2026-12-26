"""Bounded independent synthetic comparison of three ranking approaches.

This measures top-result numeric spice distance for three stated preferences;
it is not an end-to-end evaluation or a claim of general recommendation quality.
"""
from contextlib import closing
import json
from pathlib import Path
import tempfile

from backend import recommendation_assurance
from backend.catalog import mapped_records, validate_canonical
from backend.dev_api import connect
from tools.import_catalog import _database

FIXTURE=Path(__file__).resolve().parents[1]/'data/fixtures/independent_catalog'


def main():
    raw={name:json.loads((FIXTURE/(name+'.json')).read_text()) for name in ('restaurants','dishes')}
    mapping=json.loads((FIXTURE/'mapping.json').read_text())
    catalog=validate_canonical(mapped_records(raw,mapping),source='independent-synthetic-v1',availability_policy='strict')[0]
    restaurant=next(r for r in catalog['restaurants'] if r['city']=='Mysuru' and r['open'] is True and sum(
        d.get('kind')=='veg' and d.get('available') is True and d.get('allergens')==[] and
        type(d.get('spice_level')) is int and type(d.get('price_paise')) is int for d in r['dishes'])>=3)
    dishes=[d for d in restaurant['dishes'] if d.get('kind')=='veg' and d.get('available') is True and
            d.get('allergens')==[] and type(d.get('spice_level')) is int and type(d.get('price_paise')) is int][:3]
    by_id={d['id']:d for d in dishes}
    with tempfile.TemporaryDirectory() as tmp:
        db=str(Path(tmp)/'evaluation.sqlite3'); _database(db,catalog,'independent-synthetic-v1','synthetic')
        with closing(connect(db)) as conn, conn:
            conn.execute('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',(1,'veg','[]','Mysuru',500))
        session={'uid':1}
        issued=recommendation_assurance.issue(db,session,{'restaurants':[{'id':restaurant['id'],'matching_dishes':dishes}]},allow_selection=True)
        cases=[]
        for preference in (2,3,4):
            evidence=recommendation_assurance.verify(db,session,{'context_id':issued['context_id'],
                'candidate_ids':issued['candidate_ids'],'ranking':'closest_spice','spice_preference':preference})
            rows=evidence['candidates']; assert all(row['status']=='VERIFIED' for row in rows)
            ranked=by_id[rows[0]['candidate_id']]
            cheapest=min(dishes,key=lambda d:(d['price_paise'],d['id']))
            catalog_first=dishes[0]
            optimum=min(abs(d['spice_level']-preference) for d in dishes)
            assert abs(ranked['spice_level']-preference)==optimum
            cases.append({'preference':preference,'catalog_order_distance':abs(catalog_first['spice_level']-preference),
                          'cheapest_eligible_distance':abs(cheapest['spice_level']-preference),
                          'preference_rank_distance':abs(ranked['spice_level']-preference)})
    averages={name:sum(case[name] for case in cases)/len(cases) for name in
              ('catalog_order_distance','cheapest_eligible_distance','preference_rank_distance')}
    print(json.dumps({'classification':'bounded synthetic top-result spice-distance comparison; lower is better',
                      'candidate_count':len(dishes),'cases':cases,'mean_absolute_distance':averages,
                      'limitations':'Three preferences and one independent catalog subset; not task completion, latency or global optimality.'},indent=2))


if __name__=='__main__': main()
