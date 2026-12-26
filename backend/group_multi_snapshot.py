"""Verified local partitioning of one participant's multi-restaurant basket.

Every restaurant partition uses the canonical snapshot validator; a separate
aggregate check prevents partitions bypassing total budget or quantity limits.
No delivery or external transaction guarantee is implied.
"""
from backend import commerce


def snapshot(user,conf,items,restaurants):
    if not items:return commerce.snapshot(user,conf,items,restaurants,require_items=False)
    indexed={}
    for restaurant in restaurants:
        for dish in restaurant['dishes']:
            if dish['id'] in indexed:raise commerce.Rejected('Ambiguous catalog dish identity.')
            indexed[dish['id']]=restaurant['id']
    partitions={}
    for dish,quantity in items.items():
        if dish not in indexed:raise commerce.Rejected('A cart dish is no longer available.')
        partitions.setdefault(indexed[dish],{})[dish]=quantity
    if sum(items.values())>20:raise commerce.Rejected('Cart is limited to 20 items.')
    snapshots=[commerce.snapshot(user,conf,part,restaurants) for _,part in sorted(partitions.items())]
    total=sum(part['total_paise'] for part in snapshots)
    budget=conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100
    if total>budget:raise commerce.Rejected('Cart total exceeds the applicable budget.')
    return {'cart_version':conf['version'],'items':[item for part in snapshots for item in part['items']],
            'total_paise':total,'subtotal_paise':total,'fees':'not modelled',
            'restaurant_policy':'MULTIPLE_SIMULATED'}
