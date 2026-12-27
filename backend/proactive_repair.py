"""Read-only dish-loss scenarios for a currently verified meal assignment."""
from copy import deepcopy
from collections import Counter
from heapq import nsmallest
from backend import allocation_verifier, commerce, planning
from backend.search import normalized


def discover_meal_candidates(user, conf, catalog, slots, originals, *, max_checks, preferred_cuisine=None):
    """Find bounded, individually verified candidates while retaining originals."""
    counts = Counter(d['id'] for venue in catalog for d in venue['dishes'])
    listings = {d['id']: (venue, d) for venue in catalog for d in venue['dishes']
                if counts[d['id']] == 1}
    city = normalized(user['city'])
    local = [(venue, dish) for venue, dish in listings.values()
             if isinstance(venue.get('city'), str) and normalized(venue['city']) == city
             and venue.get('open') is True and dish.get('available') is True]
    missing = any(count != 1 for count in counts.values()) or any(
        not isinstance(venue.get('city'), str) or not venue['city'].strip()
        or (normalized(venue['city']) == city and (type(venue.get('open')) is not bool or
            any(type(d.get('available')) is not bool for d in venue['dishes'])))
        for venue in catalog)
    checked = 0
    truncated = False
    flexible = sum(not slot.get('locked') for slot in slots)
    allowance = max_checks // max(flexible, 1)
    pools = []
    for slot, original in zip(slots, originals):
        reference=slot.get('dish_id') if slot.get('locked') or original is None else original
        pool = [reference] if reference else []
        if not slot.get('locked'):
            comparable = listings.get(reference)
            local_count = len(local) - int(comparable in local)
            def continuity(pair):
                score, _ = planning._comparison(comparable, pair)
                cuisine=pair[0].get('cuisine')
                mismatch=bool(preferred_cuisine and
                              (not isinstance(cuisine,str) or normalized(cuisine)!=normalized(preferred_cuisine)))
                return (mismatch,)+tuple(-value for value in score)+(pair[1]['id'],)
            def price(pair):
                value = pair[1].get('price_paise')
                return (type(value) is not int or value < 0,
                        value if type(value) is int and value >= 0 else 0, continuity(pair))
            # Reserve part of the scan and pool for low-cost choices so a
            # changed whole-order limit can still be repaired.
            cheap_limit = allowance // 3
            near = nsmallest(allowance - cheap_limit,
                              (pair for pair in local if pair[1]['id'] != reference), key=continuity)
            cheap = nsmallest(allowance,
                               (pair for pair in local if pair[1]['id'] != reference), key=price)
            seen = {dish['id'] for _, dish in near}
            ordered = near + [pair for pair in cheap if pair[1]['id'] not in seen][:cheap_limit]
            truncated |= local_count > len(ordered)
            verified = []
            for venue, dish in ordered:
                # One authoritative listing suffices for a one-slot check.
                # The full basket is verified again by the proposal builder.
                checked += 1
                listing = {**venue, 'dishes':[dish]}
                verdict = allocation_verifier.verify(user, conf, [listing], [slot], [dish['id']])
                missing |= verdict['status'] == 'UNKNOWN'
                if verdict['status'] == 'VERIFIED':
                    verified.append((venue, dish))
            cheap_ids = [dish['id'] for _, dish in nsmallest(6, verified, key=price)]
            near_ids = [dish['id'] for _, dish in nsmallest(19, verified, key=continuity)]
            selected = list(dict.fromkeys(near_ids[:13] + cheap_ids + near_ids))[:19]
            truncated |= len(verified) > len(selected)
            pool.extend(selected)
        pools.append(pool)
    return pools, {'scope':'BOUNDED_CURRENT_CATALOG','checked':checked,
                   'truncated':truncated,'missing_evidence':missing}


def evaluate(user,conf,catalog,slots,assignment,candidates,scenario_specs=None):
    if not slots or set(assignment)!={s['id'] for s in slots} or set(candidates)!={s['id'] for s in slots}:
        raise ValueError('Supply one choice and candidate pool per meal.')
    choice=[assignment[s['id']] for s in slots]
    initial=allocation_verifier.verify(user,conf,catalog,slots,choice)
    if initial['status']!='VERIFIED':raise ValueError('Initial basket is not verified.')
    identities=Counter(d['id'] for r in catalog for d in r['dishes'])
    if any(identities.get(d)!=1 for d in choice):raise ValueError('Ambiguous catalog identity.')
    items={}
    for slot,dish in zip(slots,choice):items[dish]=items.get(dish,0)+slot['quantity']
    initial_snapshot=commerce.snapshot(user,conf,items,catalog)
    if initial_snapshot['total_paise']!=initial['subtotal_paise']:raise ValueError('Initial subtotal mismatch.')
    pools=[]
    for slot in slots:
        items=candidates[slot['id']]
        if not isinstance(items,list) or not 1<=len(items)<=20 or any(not isinstance(x,str) or not x for x in items):
            raise ValueError('Invalid candidates.')
        if any(identities.get(x)!=1 for x in items):raise ValueError('Unknown or ambiguous candidate.')
        if slot.get('locked'):
            if slot['dish_id'] not in items:raise ValueError('Locked selection missing.')
            items=[slot['dish_id']]
        pools.append(items)
    indexed={d['id']:(r,d) for r in catalog for d in r['dishes']}
    pool_has_unknown=False
    for slot,pool in zip(slots,pools):
        req=slot.get('requirements') or {}
        for candidate in pool:
            restaurant,dish=indexed[candidate]
            if (type(restaurant.get('open')) is not bool or type(dish.get('available')) is not bool or
                    type(dish.get('price_paise')) is not int or dish['price_paise']<0 or
                    not isinstance(dish.get('allergens'),list) or dish.get('kind') not in ('veg','egg','meat')):
                pool_has_unknown=True
            if ('jain' in (user.get('diet'),conf.get('request_diet'),req.get('diet')) and
                    type(dish.get('jain_friendly')) is not bool):pool_has_unknown=True
            if (any(conf.get(k) is not None or req.get(k) is not None for k in ('min_spice_level','max_spice_level')) and
                    (type(dish.get('spice_level')) is not int or not 1<=dish['spice_level']<=5)):pool_has_unknown=True
    original={}
    for slot,dish in zip(slots,choice):original[dish]=original.get(dish,0)+slot['quantity']
    if scenario_specs is None:
        scenario_specs=[{'type':'DISH_UNAVAILABLE','dish_id':dish_id} for dish_id in sorted(set(choice))[:3]]
        scenario_set_complete=len(set(choice))<=3
    else:
        if not isinstance(scenario_specs,list) or not 1<=len(scenario_specs)<=3:raise ValueError('Supply one to three scenarios.')
        scenario_set_complete=True
    scenarios=[]; seen_scenarios=set()
    for spec in scenario_specs:
        if not isinstance(spec,dict):raise ValueError('Invalid scenario.')
        kind=spec.get('type')
        expected={'DISH_UNAVAILABLE':{'type','dish_id'},'DISH_PRICE_INCREASE':{'type','dish_id','increase_paise'},
                  'RESTAURANT_UNAVAILABLE':{'type','restaurant_id'}}
        if kind not in expected or set(spec)!=expected[kind]:raise ValueError('Unsupported scenario.')
        target=spec.get('dish_id') if kind!='RESTAURANT_UNAVAILABLE' else spec.get('restaurant_id')
        if not isinstance(target,str) or not target:raise ValueError('Invalid scenario identity.')
        if kind=='DISH_PRICE_INCREASE' and (type(spec['increase_paise']) is not int or not 0<=spec['increase_paise']<=100000000):
            raise ValueError('Invalid price increase.')
        matching=[(r,d) for r in catalog for d in r['dishes'] if d['id']==target] if kind!='RESTAURANT_UNAVAILABLE' else []
        if kind!='RESTAURANT_UNAVAILABLE' and len(matching)!=1:raise ValueError('Unknown or ambiguous scenario dish.')
        if kind=='RESTAURANT_UNAVAILABLE' and sum(r['id']==target for r in catalog)!=1:raise ValueError('Unknown or ambiguous restaurant.')
        scenario_id=f'{kind}:{target}' + (f":{spec['increase_paise']}" if kind=='DISH_PRICE_INCREASE' else '')
        if scenario_id in seen_scenarios: raise ValueError('Duplicate scenario.')
        seen_scenarios.add(scenario_id)
        applicable=(target in choice if kind!='RESTAURANT_UNAVAILABLE' else
                    any(r['id']==target and any(d['id'] in choice for d in r['dishes']) for r in catalog))
        record={'scenario':kind,'scenario_id':scenario_id,'applies_to_basket':applicable,
                **{k:v for k,v in spec.items() if k!='type'},'hypothetical':True}
        if kind=='DISH_PRICE_INCREASE' and (type(matching[0][1].get('price_paise')) is not int or matching[0][1]['price_paise']<0):
            scenarios.append({**record,'status':'UNKNOWN_OR_INCOMPLETE','search_complete':False});continue
        hypothetical=deepcopy(catalog)
        for restaurant in hypothetical:
            if kind=='RESTAURANT_UNAVAILABLE' and restaurant['id']==target:restaurant['open']=False
            for dish in restaurant['dishes']:
                if dish['id']==target and kind=='DISH_UNAVAILABLE':dish['available']=False
                if dish['id']==target and kind=='DISH_PRICE_INCREASE':
                    dish['price_paise']+=spec['increase_paise']
        if kind!='DISH_PRICE_INCREASE' and any(s.get('locked') and (
                assignment[s['id']]==target if kind=='DISH_UNAVAILABLE' else
                any(r['id']==target and any(d['id']==assignment[s['id']] for d in r['dishes']) for r in catalog)) for s in slots):
            scenarios.append({**record,'status':'LOCKED_CUSTOMER_INTERVENTION_REQUIRED'});continue
        current=allocation_verifier.verify(user,conf,hypothetical,slots,choice)
        if current['status']=='VERIFIED':
            try:current_snapshot=commerce.snapshot(user,conf,dict(original),hypothetical)
            except commerce.Rejected:
                scenarios.append({**record,'status':'UNKNOWN_OR_INCOMPLETE','search_complete':False});continue
            if current_snapshot['total_paise']!=current['subtotal_paise']:
                scenarios.append({**record,'status':'UNKNOWN_OR_INCOMPLETE','search_complete':False});continue
            scenarios.append({**record,'status':'NO_REPAIR_NEEDED','preserved_portions':sum(s['quantity'] for s in slots),
                              'preserved_selections':len(slots),'food_subtotal_delta_paise':current['subtotal_paise']-initial['subtotal_paise'],
                              'search_complete':True});continue
        if current['status']=='UNKNOWN':
            scenarios.append({**record,'status':'UNKNOWN_OR_INCOMPLETE','search_complete':False});continue
        result=planning.plan_basket(user,conf,hypothetical,pools,original=original,
            quantities=[s['quantity'] for s in slots],original_assignment=choice,hybrid=True,max_combinations=100,
            slot_validator=lambda candidate:allocation_verifier.verify(user,conf,hypothetical,slots,candidate))
        if result['status']=='FEASIBLE':
            proposed=result['slot_assignments']
            checked=allocation_verifier.verify(user,conf,hypothetical,slots,proposed)
            if checked['status']!='VERIFIED':raise ValueError('Repair verification failed.')
            kept=sum(min(original.get(i,0),sum(s['quantity'] for s,d in zip(slots,proposed) if d==i)) for i in original)
            scenarios.append({**record,'status':'VERIFIED_REPAIR','preserved_portions':kept,
                'repair_assignment':dict(zip((s['id'] for s in slots),proposed)),
                'preserved_selections':sum(a==b for a,b in zip(choice,proposed)),
                'food_subtotal_delta_paise':checked['subtotal_paise']-initial['subtotal_paise'],
                'search_complete':result['search_complete']})
        else:
            scenarios.append({**record,'status':'NO_VERIFIED_REPAIR' if result['search_complete'] and result['status']=='INFEASIBLE' and not pool_has_unknown else 'UNKNOWN_OR_INCOMPLETE',
                              'search_complete':result['search_complete']})
    return {'status':'OK','candidate_generation_complete':False,'initial_subtotal_paise':initial['subtotal_paise'],
            'scenarios':scenarios,'scenario_set_complete':scenario_set_complete,'actionable':False}


def compare(user,conf,catalog,slots,assignments,candidates,scenarios):
    """Compare up to three verified assignments against the same scenarios."""
    if not isinstance(assignments,list) or not 1<=len(assignments)<=3 or not scenarios:
        raise ValueError('Supply up to three baskets and a common scenario set.')
    unique=set();results=[]
    for assignment in assignments:
        key=tuple(sorted(assignment.items()))
        if key in unique:raise ValueError('Duplicate assignment.')
        unique.add(key)
        result=evaluate(user,conf,catalog,slots,assignment,candidates,scenarios)
        results.append({'assignment':assignment,**result})
    patterns=[tuple(x['applies_to_basket'] for x in r['scenarios']) for r in results]
    determinate=all(all(x['status']!='UNKNOWN_OR_INCOMPLETE' for x in r['scenarios']) for r in results)
    comparable=bool(patterns and all(p==patterns[0] for p in patterns) and determinate)
    if comparable:
        for basket in results:
            applicable=[x for x in basket['scenarios'] if x['applies_to_basket']]
            basket['applicable_scenarios']=len(applicable)
            basket['verified_coverage']=sum(x['status'] in ('NO_REPAIR_NEEDED','VERIFIED_REPAIR') for x in applicable)
        def dominates(a,b):
            return (a['initial_subtotal_paise']<=b['initial_subtotal_paise'] and a['verified_coverage']>=b['verified_coverage'] and
                    (a['initial_subtotal_paise']<b['initial_subtotal_paise'] or a['verified_coverage']>b['verified_coverage']))
        for basket in results:basket['nondominated_in_compared_set']=not any(dominates(other,basket) for other in results)
    return {'status':'OK','comparison':'COMMON_DECLARED_SCENARIOS','actionable':False,'baskets':results,
            'ranking_status':('PARETO_WITHIN_COMPARED_SET' if comparable else 'INCOMPARABLE_OR_INCOMPLETE'),
            'ranking_dimensions':['minimize_current_food_subtotal','maximize_verified_coverage_over_applicable_scenarios'],
            'limitations':['No global ranking or probability claim.','Different applicability patterns are not ranked.']}
