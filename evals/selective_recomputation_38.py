"""Bounded differential evaluation of the read-only recomputation slice.

The full reference bypasses selective selection but shares domain verifiers;
this is not an independently implemented domain oracle or a scalability test.
"""
import json, time
from backend.tests.test_recommendation_assurance import RecommendationAssuranceTest
from backend import recommendation_assurance as assurance, recommendation_recomputation as subject
from backend.dev_api import connect

SCENARIOS=('unrelated_price','unrelated_availability','candidate_price','candidate_unavailable',
           'account_budget','duplicate_identity','missing_graph','reverted_catalog')
EXPECTED={'unrelated_price':(1,'VERIFIED'),'unrelated_availability':(1,'VERIFIED'),
          'candidate_price':(0,'VERIFIED'),'candidate_unavailable':(0,'REJECTED'),
          'account_budget':(0,'REJECTED'),'duplicate_identity':(0,'UNKNOWN'),
          'missing_graph':(0,'VERIFIED'),'reverted_catalog':(0,'VERIFIED')}

def main():
    results=[]
    for name in SCENARIOS:
        fixture=RecommendationAssuranceTest(methodName='test_verified_identity_and_unknown_or_incompatible_are_distinct')
        fixture.setUp()
        try:
            ref=assurance.issue(fixture.db,fixture.owner,fixture.results,now=10)
            assurance.verify(fixture.db,fixture.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']},now=11)
            baseline=fixture.owner['recommendation_recomputation_baseline']
            subject.recompute(fixture.db,fixture.owner,baseline,now=11)
            with connect(fixture.db) as db:
                original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
                catalog=json.loads(original)
                unrelated=next(d for r in catalog for d in r['dishes'] if d['id']=='ck-105')
                selected=next(d for r in catalog for d in r['dishes'] if d['id']=='ck-103')
                if name=='unrelated_price': unrelated['price_paise']+=100
                elif name=='unrelated_availability': unrelated['available']=not unrelated['available']
                elif name=='candidate_price': selected['price_paise']+=100
                elif name=='candidate_unavailable': selected['available']=False
                elif name=='account_budget': db.execute('UPDATE users SET budget=1 WHERE id=1')
                elif name=='duplicate_identity': catalog[0]['dishes'].append(dict(selected))
                elif name in ('missing_graph','reverted_catalog'): unrelated['price_paise']+=100
                db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
            if name=='missing_graph': baseline['graph']=None
            if name=='reverted_catalog':
                with connect(fixture.db) as db: db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))
            start=time.perf_counter_ns();chosen=subject.recompute(fixture.db,fixture.owner,baseline,now=11);select_ns=time.perf_counter_ns()-start
            start=time.perf_counter_ns();full=subject.recompute(fixture.db,fixture.owner,baseline,now=11,force_full=True);full_ns=time.perf_counter_ns()-start
            reused=chosen['operational_recomputation']['reused'];fresh=chosen['decisions'][0]['fresh_feasibility']
            agreement=(chosen['decisions']==full['decisions'] and chosen['status']==full['status'] and chosen['reason']==full['reason'])
            passed=agreement and (reused,fresh)==EXPECTED[name] and chosen['authorization']=='NOT_GRANTED'
            results.append({'scenario':name,'status':'PASS' if passed else 'FAIL','decision_count':1,
                'reused':reused,'recomputed':chosen['operational_recomputation']['recomputed'],
                'fresh_feasibility':fresh,'full_agreement':agreement,'selective_ns':select_ns,'full_ns':full_ns})
        finally:fixture.tearDown()
    print(json.dumps({'scope':'synthetic single-candidate empty-cart read-only','reference':'full recomputation; shared domain verifier',
      'cases':results,'pass':sum(r['status']=='PASS' for r in results),'fail':sum(r['status']=='FAIL' for r in results)},indent=2))
    if any(r['status']!='PASS' for r in results):raise SystemExit(1)
if __name__=='__main__':main()
