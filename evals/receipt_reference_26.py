"""Independent bounded reference for synthetic one-slot allocation evidence.

No application verifier or policy is imported. The supported scope is deliberately
narrow: one restaurant, one slot, canonical allergen names, no ETA, veg/nonveg,
Jain, quantity, budgets, minimum/maximum spice and a single lock. Other evidence
returns UNSUPPORTED rather than guessing. This is not an authenticity verifier.
"""
from collections import Counter


def check(payload):
    try:
        slots=payload['slots']; assignment=payload['assignment']; restaurants=payload['catalog_evidence']
        policy=payload['policy']; conf=payload['constraints']
        if len(slots)!=1 or len(restaurants)!=1 or conf.get('max_eta_minutes') is not None:
            return 'UNSUPPORTED'
        slot=slots[0]; req=slot.get('requirements') or {}; restaurant=restaurants[0]
        if set(assignment)!={slot['id']} or set(req)-{'diet','allergens','budget_paise','required_kind','min_spice_level','max_spice_level'}:
            return 'UNSUPPORTED'
        dishes=restaurant['dishes']; counts=Counter(d['id'] for d in dishes); selected=assignment[slot['id']]
        if counts[selected]!=1:return 'INCONSISTENT'
        dish=next(d for d in dishes if d['id']==selected)
        qty=slot['quantity']; price=dish.get('price_paise'); kind=dish.get('kind')
        if type(qty) is not int or not 1<=qty<=20:return 'INCONSISTENT'
        if slot.get('locked') and slot.get('dish_id')!=selected:return 'INCONSISTENT'
        if restaurant.get('open') is not True or dish.get('available') is not True or restaurant['city'].casefold()!=policy['city'].casefold():return 'INCONSISTENT'
        if kind not in ('veg','egg','meat'):return 'UNKNOWN'
        if req.get('required_kind') and req['required_kind']!=kind:return 'INCONSISTENT'
        diets=[d for d in (policy['diet'],conf.get('request_diet'),req.get('diet')) if d]
        if any(d not in ('veg','jain','eggetarian','nonveg') for d in diets):return 'UNSUPPORTED'
        if any(d in ('veg','jain') and kind!='veg' or d=='eggetarian' and kind=='meat' for d in diets):return 'INCONSISTENT'
        if 'jain' in diets and dish.get('jain_friendly') is not True:
            return 'INCONSISTENT' if dish.get('jain_friendly') is False else 'UNKNOWN'
        allergens=dish.get('allergens'); restricted=policy['allergens']+conf['request_allergens']+req.get('allergens',[])
        if any(a not in ('peanut','milk','egg') for a in restricted):return 'UNSUPPORTED'
        if not isinstance(allergens,list):
            if restricted:return 'UNKNOWN'
        elif set(restricted)&set(allergens) or kind=='veg' and 'egg' in allergens:return 'INCONSISTENT'
        if dish.get('jain_friendly') is True and kind!='veg':return 'INCONSISTENT'
        if type(price) is not int or price<0:return 'UNKNOWN'
        subtotal=qty*price
        budget=conf['budget_paise'] if conf['budget_paise'] is not None else policy['budget']*100
        if subtotal>budget or req.get('budget_paise') is not None and subtotal>req['budget_paise']:
            return 'INCONSISTENT'
        if conf.get('per_item_budget_paise') is not None and price>conf['per_item_budget_paise']:return 'INCONSISTENT'
        if conf.get('spice_required'):return 'UNKNOWN'
        for field in ('min_spice_level','max_spice_level'):
            for threshold in (conf.get(field),req.get(field)):
                if threshold is not None:
                    spice=dish.get('spice_level')
                    if type(spice) is not int or not 1<=spice<=5:return 'UNKNOWN'
                    if field=='min_spice_level' and spice<threshold or field=='max_spice_level' and spice>threshold:return 'INCONSISTENT'
        return 'CONSISTENT' if subtotal==payload['food_subtotal_paise'] else 'INCONSISTENT'
    except (KeyError,TypeError,ValueError,StopIteration):
        return 'UNSUPPORTED'
