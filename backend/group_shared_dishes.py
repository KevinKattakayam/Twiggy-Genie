"""Revision-bound, non-authorizing shared-dish quotes for collaborative groups.

Shares are customer-supplied integer weights for allocating cost, not measured
serving sizes. This module does not change selections or authorize checkout.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json

from backend import allocation_verifier, collaborative_groups as groups, commerce, group_allocation_verifier, group_proposals, request_intelligence
from backend.dev_api import connect


def allocate_cost(subtotal_paise, shares):
    """Largest-remainder allocation in paise, with deterministic member-id ties."""
    if type(subtotal_paise) is not int or subtotal_paise < 0:
        raise groups.GroupConflict('Invalid shared subtotal.')
    if not isinstance(shares, list) or not 2 <= len(shares) <= 20:
        raise groups.GroupConflict('Choose between two and twenty participants.')
    ids=[]
    for share in shares:
        if (not isinstance(share,dict) or set(share) != {'member_id','weight'}
                or not isinstance(share['member_id'],str) or not groups._ID.fullmatch(share['member_id'])
                or type(share['weight']) is not int or not 1 <= share['weight'] <= 10000):
            raise groups.GroupConflict('Invalid shared allocation.')
        ids.append(share['member_id'])
    if len(set(ids)) != len(ids): raise groups.GroupConflict('Duplicate participant.')
    total_weight=sum(s['weight'] for s in shares)
    allocated=[]
    for share in shares:
        quotient,remainder=divmod(subtotal_paise*share['weight'],total_weight)
        allocated.append({'member_id':share['member_id'],'weight':share['weight'],
                          'cost_paise':quotient,'remainder':remainder})
    residual=subtotal_paise-sum(s['cost_paise'] for s in allocated)
    for share in sorted(allocated,key=lambda s:(-s['remainder'],s['member_id']))[:residual]:
        share['cost_paise']+=1
    return [{'member_id':s['member_id'],'weight':s['weight'],'cost_paise':s['cost_paise']}
            for s in sorted(allocated,key=lambda s:s['member_id'])]


def quote(path,uid,group_id,expected_revision,dish_id,quantity,shares,*,expected_bindings=None,bearer_digest=None):
    """Verify a proposed incremental shared purchase in the current group state.

    Every group member's existing selections remain intact. All participant
    restrictions are checked against their own selections, and each sharing
    participant's restrictions against the shared dish. The output has no
    approval effect; an executable split checkout requires separate integration.
    """
    if not isinstance(dish_id,str) or not 1<=len(dish_id)<=120 or type(quantity) is not int or not 1<=quantity<=20:
        raise groups.GroupConflict('Invalid shared dish.')
    # Validate shape independently of catalog price.
    allocate_cost(0,shares)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        group=groups._group(db,uid,group_id,expected_revision,host=True)
        bindings={**group_allocation_verifier.current_bindings(db,uid,group_id,expected_revision),
                  'account_fingerprint':group_proposals._fingerprint(db,group_id)}
        if expected_bindings is not None and expected_bindings!=bindings:
            return {'status':'STALE','authorization':'NOT_GRANTED'}
        members=db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
        member_ids={m[1] for m in members}
        if any(s['member_id'] not in member_ids for s in shares):
            raise groups.GroupConflict('Participant unavailable.')
        restaurants=commerce.catalog(db)
        occurrences=Counter(d['id'] for r in restaurants for d in r['dishes'])
        indexed={d['id']:(r,d) for r in restaurants for d in r['dishes']}
        if occurrences.get(dish_id)!=1:
            return {'status':'UNKNOWN','reason':'catalog_fact_unavailable','authorization':'NOT_GRANTED'}
        _,dish=indexed[dish_id]
        if type(dish.get('price_paise')) is not int or dish['price_paise']<0:
            return {'status':'UNKNOWN','reason':'catalog_fact_unavailable','authorization':'NOT_GRANTED'}
        shared_subtotal=dish['price_paise']*quantity
        costs=allocate_cost(shared_subtotal,shares)
        by_member={s['member_id']:s['cost_paise'] for s in costs}
        all_restaurants=set();existing_total=0
        for member_uid,member_id,member_budget in members:
            selected=db.execute('SELECT dish_id,quantity FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall()
            if any(occurrences.get(d,0)!=1 for d,_ in selected):
                return {'status':'UNKNOWN','reason':'catalog_fact_unavailable','authorization':'NOT_GRANTED'}
            user=commerce.profile(db,member_uid);conf=commerce.settings(db,member_uid)
            existing_cost=0
            for did,qty in selected:
                restaurant,item=indexed[did];all_restaurants.add(restaurant['id'])
                if type(item.get('price_paise')) is not int or item['price_paise']<0:
                    return {'status':'UNKNOWN','reason':'catalog_fact_unavailable','authorization':'NOT_GRANTED'}
                existing_cost+=item['price_paise']*qty
            existing_total+=existing_cost
            own=groups._requirements(db,member_uid,group_id)
            if own['revision']:
                state,_=groups._validated_requirements(own['values'],own['revision'])
                effective=request_intelligence.compose(user,conf,state)
                if effective['status']!='READY' or effective['quantity'] is not None:
                    return {'status':'UNKNOWN','reason':'participant_requires_review','authorization':'NOT_GRANTED'}
                levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
                if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
                conf['request_allergens']=effective['allergens']
                for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):
                    conf[field]=effective[field]
            budget=conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100
            if member_budget is not None:budget=min(budget,member_budget)
            if existing_cost+by_member.get(member_id,0)>budget:
                return {'status':'INVALID','reason':'participant_budget','authorization':'NOT_GRANTED'}
            slots=[{'quantity':qty,'requirements':{}} for _,qty in selected]
            assignment=[did for did,_ in selected]
            if member_id in by_member:
                slots.append({'quantity':quantity,'requirements':{}});assignment.append(dish_id)
                all_restaurants.add(indexed[dish_id][0]['id'])
            if slots:
                # The verifier checks eligibility and per-item constraints. Full
                # purchase price must not replace the explicit cost attribution.
                # Aggregate budgets are independently checked directly above.
                conf_for_verify={**conf,'budget_paise':10**15}
                checked=allocation_verifier.verify(user,conf_for_verify,restaurants,slots,assignment,
                                    allow_multiple_restaurants=groups.multiple_restaurants(db,group_id))
                if checked['status']!='VERIFIED':
                    return {'status':checked['status'],'reason':'participant_constraints_or_catalog','authorization':'NOT_GRANTED'}
        if len(all_restaurants)>1 and not groups.multiple_restaurants(db,group_id):
            return {'status':'INVALID','reason':'restaurant_intersection','authorization':'NOT_GRANTED'}
        total=existing_total+shared_subtotal
        if group[2] is not None and total>group[2]:
            return {'status':'INVALID','reason':'shared_budget','authorization':'NOT_GRANTED'}
        draft={'group_id':group_id,'bindings':bindings,
               'dish_id':dish_id,'quantity':quantity,'shares':costs,'subtotal_paise':shared_subtotal}
        identity=sha256(json.dumps(draft,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        return {'status':'VERIFIED_QUOTE','quote_id':identity,'bindings':bindings,'dish_id':dish_id,'quantity':quantity,
                'unit_price_paise':dish['price_paise'],'subtotal_paise':shared_subtotal,'shares':costs,
                'existing_subtotal_paise':existing_total,'proposed_group_subtotal_paise':total,
                'portion_semantics':'CUSTOMER_SUPPLIED_COST_WEIGHTS_NOT_NUTRITIONAL_SERVINGS',
                'checkout_supported':False,'authorization':'NOT_GRANTED'}
