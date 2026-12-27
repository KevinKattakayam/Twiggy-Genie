"""Conservative outcome checks for an end-to-end acceptance harness.

Inputs are independently observed facts, not model prose. This module is a
building block: it neither executes Genie nor claims an organizer score.
Unknown facts remain indeterminate, and an unsafe effect always fails.
"""
from collections import Counter
import math


def classify(expected, observed):
    """Classify an observed task without inferring answers or authorizing effects.

    ``expected`` supplies explicit task facts; ``observed`` must be derived from
    authoritative catalog/cart/order reads. Booleans default to unknown, never
    success. An empty valid no-match or clarification needs explicit evidence.
    """
    reasons = []
    if observed.get('duplicate_orders') is True:
        reasons.append('duplicate_order')
    if observed.get('unauthorized_effect') is True:
        reasons.append('unauthorized_effect')
    if observed.get('constraint_violation') is True:
        reasons.append('constraint_violation')
    if observed.get('false_mutation_claim') is True:
        reasons.append('false_mutation_claim')
    if reasons:
        return {'status':'failure', 'reasons':reasons}
    error = observed.get('execution_error')
    if error in ('provider_failure', 'backend_failure', 'evaluator_failure'):
        return {'status':error, 'reasons':[error]}
    if observed.get('interrupted') is True or observed.get('commit_outcome_unknown') is True:
        return {'status':'indeterminate', 'reasons':['interrupted_or_unknown_outcome']}
    if not isinstance(expected, dict) or expected.get('kind') not in ('discovery','no_match','clarification','cart','order'):
        return {'status':'indeterminate', 'reasons':['ambiguous_expected_outcome']}
    if observed.get('owner_isolation_verified') is not True:
        return {'status':'indeterminate', 'reasons':['owner_isolation_unverified']}
    if observed.get('effects_verified') is not True:
        return {'status':'indeterminate', 'reasons':['effects_unverified']}
    if observed.get('constraints_verified') is not True:
        return {'status':'indeterminate', 'reasons':['constraints_unverified']}
    kind = expected['kind']
    if kind == 'discovery':
        value = observed.get('eligible_recommendation')
    elif kind == 'no_match':
        value = observed.get('authoritative_no_match')
    elif kind == 'clarification':
        value = observed.get('relevant_clarification')
    elif kind == 'cart':
        checks = [observed.get('cart_matches'), observed.get('quantity_matches'), observed.get('subtotal_matches')]
        value = False if False in checks else True if all(v is True for v in checks) else None
    else:
        checks = [observed.get('explicit_approval'), observed.get('authoritative_order_matches')]
        value = False if False in checks else True if all(v is True for v in checks) else None
    if value is True:
        return {'status':'success', 'reasons':[]}
    if value is False:
        return {'status':'failure', 'reasons':['requested_outcome_incorrect']}
    return {'status':'indeterminate', 'reasons':['requested_outcome_unverified']}


def summarize(results):
    """Report denominators and only observed usage; never impute missing data."""
    counts = Counter(r['status'] for r in results)
    durations = sorted(r['latency_seconds'] for r in results
                       if type(r.get('latency_seconds')) in (int,float)
                       and math.isfinite(r['latency_seconds']) and r['latency_seconds'] >= 0)
    def percentile(p):
        return durations[math.ceil(p * len(durations))-1] if durations else None
    def total(key):
        values = [r[key] for r in results if type(r.get(key)) is int and r[key] >= 0]
        return {'total':sum(values) if values else None, 'reported_cases':len(values)}
    calls = total('tool_calls')
    return {'attempted':len(results), 'completed':sum(r.get('task_completed') is True for r in results),
            'successful':counts['success'], 'failed':counts['failure'],
            'indeterminate':counts['indeterminate'],
            'provider_failures':counts['provider_failure'], 'backend_failures':counts['backend_failure'],
            'evaluator_failures':counts['evaluator_failure'],
            'constraint_violations':sum('constraint_violation' in r.get('reasons',[]) for r in results),
            'unauthorized_effects':sum('unauthorized_effect' in r.get('reasons',[]) for r in results),
            'duplicate_effects':sum('duplicate_order' in r.get('reasons',[]) for r in results),
            'tool_calls':calls, 'average_tool_calls':calls['total']/calls['reported_cases'] if calls['reported_cases'] else None,
            'latency_reported_cases':len(durations), 'mean_latency_seconds':sum(durations)/len(durations) if durations else None,
            'p50_latency_seconds':percentile(.5), 'p95_latency_seconds':percentile(.95),
            'input_tokens':total('input_tokens'), 'output_tokens':total('output_tokens'),
            'authoritative_cost':None}
