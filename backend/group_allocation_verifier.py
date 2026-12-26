"""Independent, read-only feasibility checks for bounded multi-slot group plans.

Uses account and group facts directly, never a solver feasibility flag. Results
are non-authorizing and hide individual restriction values from other members.
"""
from collections import Counter
from contextlib import closing
from backend import allocation_verifier, catalog_revision, collaborative_groups as groups, commerce, request_intelligence
from backend.dev_api import connect


def current_bindings(db,uid,group_id,expected_revision):
    """Capture non-authorizing revision evidence without private policy values."""
    group=groups._group(db,uid,group_id,expected_revision,host=True)
    catalog=catalog_revision.current(db)
    if catalog is None:raise groups.GroupConflict('Catalog revision is unavailable.')
    members=[]
    for user_id,member_id,selection_revision in db.execute(
            'SELECT user_id,member_id,selection_revision FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
        requirements=groups._requirements(db,user_id,group_id)
        conf=commerce.settings(db,user_id)
        members.append({'member_id':member_id,'selection_revision':selection_revision,
                        'requirements_revision':requirements['revision'],'cart_revision':conf['version']})
    recovery=getattr(db,'recovery_binding',None)
    return {'group_revision':group[1],'catalog_revision':catalog,'members':members,
            'recovery_epoch':recovery.get('epoch') if isinstance(recovery,dict) else None,
            'account_state':'REVALIDATED_NOT_INDEPENDENTLY_REVISIONED'}


def verify_in_transaction(db,uid,group_id,expected_revision,slots,assignment,*,catalog=None):
    group=groups._group(db,uid,group_id,expected_revision,host=True)
    members=db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
    member_map={member_id:(member_uid,budget) for member_uid,member_id,budget in members}
    if (not isinstance(slots,list) or not isinstance(assignment,(list,tuple)) or len(slots)!=len(assignment)
            or len(slots)==0 or len(slots)>20
            or any(not isinstance(x,dict) or set(x)!={'member_id','quantity','candidates'} for x in slots)):
        return {'status':'INVALID','reasons':['participant_coverage']}
    if any(not isinstance(x.get('member_id'),str) or type(x.get('quantity')) is not int or not 1<=x['quantity']<=20
           or not isinstance(x.get('candidates'),list) or not 1<=len(x['candidates'])<=20
           or any(not isinstance(c,str) or not 1<=len(c)<=120 for c in x['candidates']) for x in slots):
        return {'status':'INVALID','reasons':['assignment_invalid']}
    if sum(x['quantity'] for x in slots)>20:return {'status':'INVALID','reasons':['quantity']}
    ids=[x['member_id'] for x in slots]
    if set(ids)!=set(member_map):return {'status':'INVALID','reasons':['participant_coverage']}
    restaurants=commerce.catalog(db) if catalog is None else catalog
    occurrences=Counter(d['id'] for restaurant in restaurants for d in restaurant['dishes'])
    indexed={d['id']:(r,d) for r in restaurants for d in r['dishes']}
    total=0;restaurant_ids=set();unknown=False
    # Each member is checked as a whole basket, so multiple individually cheap
    # slots cannot evade that participant's budget or aggregate quantity.
    for member_id,(member_uid,budget) in member_map.items():
        member_pairs=[(slot,dish) for slot,dish in zip(slots,assignment) if slot['member_id']==member_id]
        chosen={}; member_slots=[]; member_assignment=[]
        for slot,dish_id in member_pairs:
            if not isinstance(dish_id,str) or dish_id not in slot['candidates']:
                return {'status':'INVALID','reasons':['assignment_invalid']}
            # Selections use (group, participant, dish) as identity; duplicate
            # slots would lose identity at apply time, so reject them.
            if dish_id in chosen:return {'status':'INVALID','reasons':['duplicate_participant_dish']}
            chosen[dish_id]=slot['quantity']
            if occurrences.get(dish_id,0)!=1:
                unknown=True;continue
            restaurant,_=indexed[dish_id];restaurant_ids.add(restaurant['id'])
            member_slots.append({'quantity':slot['quantity'],'requirements':{}});member_assignment.append(dish_id)
        selected=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,member_uid)).fetchall()
        if any(locked and chosen.get(dish)!=qty for dish,qty,locked in selected):
            return {'status':'INVALID','reasons':['locked_selection']}
        user=commerce.profile(db,member_uid);conf=commerce.settings(db,member_uid)
        if budget is not None:conf['budget_paise']=min(budget,conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100)
        own=groups._requirements(db,member_uid,group_id)
        if own['revision']:
            state,_=groups._validated_requirements(own['values'],own['revision'])
            effective=request_intelligence.compose(user,conf,state)
            if effective['status']!='READY':return {'status':'UNKNOWN','reasons':['participant_requires_review']}
            if effective['quantity'] is not None and effective['quantity']!=sum(chosen.values()):
                return {'status':'INVALID','reasons':['participant_quantity']}
            levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
            if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
            conf['request_allergens']=effective['allergens']
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):
                conf[field]=effective[field]
        if len(member_slots)!=len(member_pairs):continue
        verified=allocation_verifier.verify(user,conf,restaurants,member_slots,member_assignment,
                                            allow_multiple_restaurants=groups.multiple_restaurants(db,group_id))
        if verified['status']=='INVALID':return {'status':'INVALID','reasons':['participant_constraints']}
        if verified['status']!='VERIFIED' or verified['subtotal_paise'] is None:unknown=True
        else:total+=verified['subtotal_paise']
    if len(restaurant_ids)>1 and not groups.multiple_restaurants(db,group_id):return {'status':'INVALID','reasons':['restaurant_intersection']}
    if unknown:return {'status':'UNKNOWN','reasons':['catalog_or_constraint_unknown']}
    if group[2] is not None and total>group[2]:return {'status':'INVALID','reasons':['shared_budget']}
    return {'status':'VERIFIED','subtotal_paise':total,'catalog_revision':catalog_revision.current(db),'group_revision':group[1],
            'authorization':'NOT_GRANTED'}


def verify(path,uid,group_id,expected_revision,slots,assignment,*,expected_bindings=None,bearer_digest=None):
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        bindings=current_bindings(db,uid,group_id,expected_revision)
        if expected_bindings is not None and bindings!=expected_bindings:
            return {'status':'STALE','reason':'bound_revisions_changed','authorization':'NOT_GRANTED'}
        return {**verify_in_transaction(db,uid,group_id,expected_revision,slots,assignment),
                'bindings':bindings,'authorization':'NOT_GRANTED'}
