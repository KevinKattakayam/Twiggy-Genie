"""Independently recheck a draft allocation against authoritative facts."""
from collections import Counter
from backend.policy import catalog_facts, evaluate, valid_price
from backend.eta import dish_eta
from backend.search import normalized


def verify(user, constraints, restaurants, slots, assignment, *, allow_multiple_restaurants=False):
    if len(slots)!=len(assignment) or not slots:
        return {'status':'INVALID','reasons':['incomplete_allocation']}
    indexed={}
    ambiguous=set()
    for restaurant in restaurants:
        for dish in restaurant['dishes']:
            dish_id=dish['id']
            if dish_id in indexed:
                ambiguous.add(dish_id)
            indexed[dish_id]=(restaurant,dish)
    total=0; restaurant_id=None; estimates=[]; counts=Counter(); reasons=[]; unknown=[]
    restrictions=frozenset(user['allergens']+constraints['request_allergens'])
    for slot,dish_id in zip(slots,assignment):
        if slot.get('locked') and slot.get('dish_id')!=dish_id:
            reasons.append('locked_selection'); continue
        if dish_id in ambiguous:
            unknown.append('dish_identity_ambiguous'); continue
        found=indexed.get(dish_id)
        if not found: unknown.append('dish_missing'); continue
        restaurant,dish=found
        if restaurant.get('open') is not True or dish.get('available') is not True or normalized(restaurant['city'])!=normalized(user['city']):
            reasons.append('availability')
        if not allow_multiple_restaurants and restaurant_id is not None and restaurant_id!=restaurant['id']: reasons.append('restaurant_intersection')
        restaurant_id=restaurant['id']
        quantity=slot.get('quantity')
        if type(quantity) is not int or not 1<=quantity<=20: reasons.append('quantity'); continue
        counts[dish_id]+=quantity
        requirements=slot.get('requirements') or {}
        if not isinstance(requirements,dict):
            reasons.append('slot_restrictions_invalid'); continue
        if set(requirements) - {'diet','required_kind','allergens','budget_paise','min_spice_level','max_spice_level'}:
            unknown.append('unsupported_slot_requirement'); continue
        required_kind=requirements.get('required_kind')
        if required_kind is not None:
            if required_kind not in ('veg','egg','meat'): reasons.append('slot_kind_invalid')
            elif dish.get('kind') not in ('veg','egg','meat'): unknown.append('dish_kind_unknown')
            elif dish['kind'] != required_kind: reasons.append('slot_kind_mismatch')
        slot_allergens=requirements.get('allergens',[])
        if not isinstance(slot_allergens,list) or any(not isinstance(a,str) or not a.strip() for a in slot_allergens):
            reasons.append('slot_restrictions_invalid'); continue
        slot_restrictions=restrictions.union(slot_allergens)
        for diet in (user['diet'],constraints.get('request_diet'),requirements.get('diet')):
            if diet:
                verdict=evaluate(diet,slot_restrictions,catalog_facts(dish))
                for reason in verdict.reasons:
                    # A listed negative is a known conflict; an absent Jain
                    # fact remains unknown and must not imply infeasibility.
                    missing=(reason in {'ALLERGEN_DATA_UNKNOWN','DISH_DIET_UNKNOWN'} or
                             (reason=='JAIN_NOT_CONFIRMED' and dish.get('jain_friendly') is not False))
                    (unknown if missing else reasons).append(reason)
        if not valid_price(dish): unknown.append('price_unknown')
        else:
            total+=dish['price_paise']*quantity
            if constraints.get('per_item_budget_paise') is not None and dish['price_paise']>constraints['per_item_budget_paise']: reasons.append('per_item_budget')
            slot_budget=requirements.get('budget_paise')
            if slot_budget is not None:
                if type(slot_budget) is not int or slot_budget<0: reasons.append('slot_budget_invalid')
                elif dish['price_paise']*quantity>slot_budget: reasons.append('slot_budget')
        spice=dish.get('spice_level')
        if constraints.get('spice_required'): unknown.append('spice_unknown')
        for field,op in (('min_spice_level','min'),('max_spice_level','max')):
            for value in (constraints.get(field),requirements.get(field)):
                if value is not None:
                    if type(value) is not int or not 1<=value<=5: reasons.append('spice_requirement_invalid')
                    elif type(spice) is not int or not 1<=spice<=5: unknown.append('spice_unknown')
                    elif (op=='min' and spice<value) or (op=='max' and spice>value): reasons.append('spice')
        estimates.append(dish_eta(user,restaurant,dish))
    if sum(counts.values())>20: reasons.append('quantity')
    budget=constraints['budget_paise'] if constraints['budget_paise'] is not None else user['budget']*100
    if total>budget: reasons.append('budget')
    if constraints.get('max_eta_minutes') is not None:
        if not estimates or None in estimates: unknown.append('eta_unknown')
        elif max(estimates)>constraints['max_eta_minutes']: reasons.append('eta_limit')
    return {'status':'INVALID' if reasons else 'UNKNOWN' if unknown else 'VERIFIED',
            'reasons':sorted(set(reasons+unknown)),
            'subtotal_paise':None if {'price_unknown','dish_missing','dish_identity_ambiguous'}.intersection(unknown) else total,
            'fees_and_taxes':'not modelled'}
