"""Read-only, bounded diagnosis of supported meal-slot requirements.

All other requirements remain immutable background. No action or approval is
created. The oracle shares the authoritative allocation verifier but does not
use the planner's search, pruning or frontier implementation.
"""
from copy import deepcopy
from itertools import product, combinations
from math import prod
from collections import Counter
from backend import allocation_verifier, commerce


def diagnose_slot_budgets(user, constraints, catalog, slots, candidates, *, max_assignments=1000, max_calls=16):
    # Removing a conjunctive slot predicate does not alter assignment dimensions,
    # candidate generation, account policy, quantity or locks. The fixed pools
    # are caller supplied and never claimed to cover the complete catalog.
    fields=('budget_paise','diet','allergens','required_kind','min_spice_level','max_spice_level')
    selected=[(s['id'],field,(s.get('requirements') or {})[field]) for s in slots for field in fields
              if (s.get('requirements') or {}).get(field) not in (None,[])]
    ids=[f'slot:{slot_id}:{field}' for slot_id,field,_ in selected]
    shared=constraints.get('budget_paise');profile_budget=user.get('budget')
    # Clearing an order override is monotone only when the resulting profile
    # default is no stricter than the override. Other cases remain background.
    shared_supported=(type(shared) is int and shared>=0 and type(profile_budget) is int
                      and profile_budget>=0 and profile_budget*100>=shared)
    if shared_supported: ids.append('order:budget_paise')
    base={'scope':'SUPPLIED_CANDIDATES_ONLY','candidate_generation_complete':False,'constraints':ids,
          'constraint_details':[{'id':f'slot:{slot_id}:{field}','scope':'meal_slot','kind':field,
               'source':'authoritative_meal_intent','protected':field in ('diet','allergens'),
               'diagnostic_removal_is_authorization':False} for slot_id,field,_ in selected],
          'shared_budget_diagnosis':('SUPPORTED_PROFILE_FALLBACK' if shared_supported else 'IMMUTABLE_OR_UNSUPPORTED'),
          'immutable_background':'account, catalog, quantity, lock and all non-diagnostic order requirements',
          'oracle_calls':0,'assignment_examinations':0,'cache_hits':0,
          'actionable':False,'algorithm':'deletion_with_exhaustive_verifier'}
    if shared_supported:
        base['constraint_details'].append({'id':'order:budget_paise','scope':'order','kind':'budget_paise',
            'source':'authoritative_order_settings','protected':False,'diagnostic_removal_is_authorization':False})
    if len(ids)>6 or len(candidates)!=len(slots) or not slots or any(not c for c in candidates):
        return {**base,'status':'UNSUPPORTED'}
    pools=[sorted(set(c)) for c in candidates]
    space=prod(len(c) for c in pools);base['declared_assignments']=space
    if space>max_assignments:
        return {**base,'status':'INCOMPLETE_SEARCH'}
    all_dishes=[d for r in catalog for d in r['dishes']]
    counts=Counter(d['id'] for d in all_dishes)
    referenced=set().union(*map(set,pools))
    if any(counts.get(x)!=1 for x in referenced):
        return {**base,'status':'UNKNOWN_AUTHORITATIVE_INFORMATION'}
    index={d['id']:(r,d) for r in catalog for d in r['dishes']}
    if any(index[x][0].get('open') not in (True,False) or index[x][1].get('available') not in (True,False) for x in referenced):
        return {**base,'status':'UNKNOWN_AUTHORITATIVE_INFORMATION'}
    last_witness=None
    def evaluate(active):
        nonlocal last_witness
        last_witness=None
        if base['oracle_calls']>=max_calls: return 'DIAGNOSTIC_BUDGET_EXHAUSTED'
        base['oracle_calls']+=1
        trial=deepcopy(slots)
        trial_conf=dict(constraints)
        if shared_supported and 'order:budget_paise' not in active: trial_conf['budget_paise']=None
        for slot in trial:
            for field in fields:
                key=f"slot:{slot['id']}:{field}"
                if key not in active: (slot.get('requirements') or {}).pop(field,None)
        unknown=False
        for choice in product(*pools):
            base['assignment_examinations']+=1
            verification=allocation_verifier.verify(user,trial_conf,catalog,trial,choice)
            verdict=verification['status']
            if verdict=='VERIFIED':
                items=Counter()
                for slot,dish_id in zip(trial,choice):items[dish_id]+=slot['quantity']
                try:
                    snapshot=commerce.snapshot(user,trial_conf,dict(items),catalog)
                except commerce.Rejected:
                    unknown=True
                    continue
                if snapshot['total_paise']!=verification['subtotal_paise']:
                    unknown=True
                    continue
                last_witness={'assignment':dict(zip((s['id'] for s in slots),choice)),
                              'verified_food_subtotal_paise':verification['subtotal_paise']}
                return 'VERIFIED_FEASIBLE'
            if verdict=='UNKNOWN': unknown=True
        return 'UNKNOWN_AUTHORITATIVE_INFORMATION' if unknown else 'PROVEN_INFEASIBLE_IN_DECLARED_SPACE'
    cache={}
    def oracle(active):
        nonlocal last_witness
        key=frozenset(active)
        if key in cache:
            base['cache_hits']+=1
            result,last_witness=cache[key]
            return result
        result=evaluate(active)
        if result!='DIAGNOSTIC_BUDGET_EXHAUSTED':cache[key]=(result,last_witness)
        return result
    active=list(ids); outcome=oracle(active)
    if outcome!='PROVEN_INFEASIBLE_IN_DECLARED_SPACE': return {**base,'status':outcome}
    for key in ids:
        trial=[x for x in active if x!=key];result=oracle(trial)
        if result=='PROVEN_INFEASIBLE_IN_DECLARED_SPACE': active=trial
        elif result!='VERIFIED_FEASIBLE': return {**base,'status':result,'candidate_conflict':active}
    counterfactuals=[];counterfactuals_complete=True
    for key in active:
        # Safety and dietary predicates may be explained hypothetically, but
        # no suggestion to remove them is emitted, even as a witness.
        if not key.endswith(':budget_paise'): continue
        result=oracle([x for x in ids if x!=key])
        if result=='VERIFIED_FEASIBLE':
            if key=='order:budget_paise':
                sufficient=last_witness['verified_food_subtotal_paise']
                counterfactuals.append({'hypothetical_removed_constraint':key,**last_witness,'actionable':False,
                    'current_shared_budget_paise':shared,'sufficient_for_witness_paise':sufficient,
                    'additional_for_witness_paise':max(0,sufficient-shared),'minimum_increase_proven':False})
                continue
            slot=next(s for s in slots if f"slot:{s['id']}:budget_paise"==key)
            dish=index[last_witness['assignment'][slot['id']]][1]
            sufficient=dish['price_paise']*slot['quantity']
            current=slot['requirements']['budget_paise']
            if type(current) is not int or current<0:
                counterfactuals_complete=False
                continue
            counterfactuals.append({'hypothetical_removed_constraint':key,**last_witness,'actionable':False,
                'current_slot_budget_paise':current,'sufficient_for_witness_paise':sufficient,
                'additional_for_witness_paise':max(0,sufficient-current),'minimum_increase_proven':False})
        elif result in ('DIAGNOSTIC_BUDGET_EXHAUSTED','UNKNOWN_AUTHORITATIVE_INFORMATION'):
            counterfactuals_complete=False
    background_status=('UNSUPPORTED_BACKGROUND_INFEASIBILITY'
                       if shared is not None and not shared_supported else 'IMMUTABLE_BACKGROUND_INFEASIBLE')
    conflicts=[]; enumeration_complete=False;termination='NOT_ATTEMPTED'
    if active and len(ids)<=4:
        enumeration_complete=True;termination='EXHAUSTED'
        for size in range(len(ids)+1):
            for subset in combinations(ids,size):
                outcome=oracle(subset)
                if outcome not in ('VERIFIED_FEASIBLE','PROVEN_INFEASIBLE_IN_DECLARED_SPACE'):
                    enumeration_complete=False;termination=outcome;break
                if outcome=='PROVEN_INFEASIBLE_IN_DECLARED_SPACE' and subset and all(
                    oracle([x for x in subset if x!=item])=='VERIFIED_FEASIBLE' for item in subset):
                    conflicts.append(list(subset))
            if not enumeration_complete:break
    smallest_found=min(map(len,conflicts)) if conflicts else None
    return {**base,'status':'SUBSET_MINIMAL_CONFLICT' if active else background_status,
            'conflict':active,'minimum_cardinality_proven':False,
            'smallest_conflict_size_found':smallest_found,'minimal_conflicts':conflicts,
            'conflict_enumeration_complete':enumeration_complete,'enumeration_termination':termination,
            'informational_counterfactuals':counterfactuals,'counterfactuals_complete':counterfactuals_complete,
            'limitations':['Only supported slot predicates and monotone shared-budget overrides are diagnosed.',
                           'Counterfactuals are informational and are not approved proposals.']}
