"""Versioned development comparison registry, synthetic scope only.

These pre-existing fixtures are development data, not held-out evaluation.
Do not combine component checks into a product-success percentage.
"""
from evals import generalization, receipt_validation_26, receipt_reference_26, scoped_repair_comparison
from backend import decision_receipt


def run():
    catalog=generalization.run()
    receipts=[]
    mapping={'VERIFIED_AGAINST_CAPTURED_EVIDENCE':'CONSISTENT','INCONSISTENT_DECISION':'INCONSISTENT',
             'INCONSISTENT_EVIDENCE':'INCONSISTENT','UNKNOWN_EVIDENCE':'UNKNOWN'}
    for name,payload in receipt_validation_26.cases():
        expected=receipt_reference_26.check(payload)
        actual=decision_receipt.verify({'payload':payload,'sha256':decision_receipt.digest(payload)},17)['status']
        receipts.append({'case':'receipt-'+name,'expected':expected,'actual':actual,
                         'status':'indeterminate' if expected=='UNSUPPORTED' else
                         'passed' if mapping.get(actual)==expected else 'failed'})
    repair=scoped_repair_comparison.run()
    cases=[]
    for item in repair['cases']:
        ref=item['preservation_exhaustive']['verified_feasible']
        actual=item['hybrid_results']['hybrid_exact']['verified_feasible']
        unknown=item['scenario']=='missing allergen facts'
        cases.append({'case':'repair-'+item['scenario'],
                      'expected':'UNKNOWN_FACTS_PRESENT' if unknown else 'VERIFIED_FEASIBLE' if ref else 'INFEASIBLE_IN_SUPPLIED_SPACE',
                      'actual':'VERIFIED_FEASIBLE' if actual else 'NO_VERIFIED_ASSIGNMENT',
                      'status':'indeterminate' if unknown else 'passed' if ref==actual else 'failed',
                      'reference_assignments_examined':item['candidate_combinations'],
                      'frontier_exact_match':item['hybrid_exact_frontier_match']})
    return {'registry_version':1,'dataset':'existing synthetic development fixtures; not held out',
            'classification':'component-level; no model, HTTP, or checkout evaluation',
            'suites':[{'name':'independent_catalog_backend','cases':catalog['checks'],
                       'reference':'fixed adjudications; shares application policy and commerce'},
                      {'name':'captured_receipt','cases':receipts,'reference':'separate limited one-slot verifier'},
                      {'name':'scoped_repair','cases':cases,'reference':'independent finite enumerator; application solver/verifier shared'}],
            'excluded':'Provider, conversation, mutation, concurrency, receipt authenticity and real-world accuracy are not measured.'}


def main():
    import json,sys
    report=run()
    for suite in report['suites']:
        for status in ('passed','failed','indeterminate'):
            suite[status]=sum(c['status']==status for c in suite['cases'])
    print(json.dumps(report,indent=2))
    return int(any(s['failed'] for s in report['suites']))

if __name__=='__main__':raise SystemExit(main())
