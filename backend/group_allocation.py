"""Bounded group allocation using the existing solver and an independent verifier.

Returns proposals for review only. No selections, cart, orders or approvals are
modified. Candidate pools are explicitly caller supplied and not exhaustive.
"""
from contextlib import closing
from backend import catalog_revision, collaborative_groups as groups, commerce, group_allocation_verifier, planning
from backend.dev_api import connect


def plan(path,uid,group_id,expected_revision,slots,*,max_combinations=1000):
    if (not isinstance(slots,list) or not slots or len(slots)>20 or type(max_combinations) is not int
            or not 1<=max_combinations<=1000):raise groups.GroupConflict('Invalid group allocation request.')
    for slot in slots:
        if (not isinstance(slot,dict) or set(slot)!={'member_id','quantity','candidates'}
                or not isinstance(slot['member_id'],str) or type(slot['quantity']) is not int or not 1<=slot['quantity']<=20
                or not isinstance(slot['candidates'],list) or not 1<=len(slot['candidates'])<=20
                or any(not isinstance(x,str) or not 1<=len(x)<=120 for x in slot['candidates'])):
            raise groups.GroupConflict('Invalid group allocation request.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');group=groups._group(db,uid,group_id,expected_revision,host=True)
        members=db.execute('SELECT user_id,member_id FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
        ids=[s['member_id'] for s in slots]
        if len(ids)!=len(members) or len(set(ids))!=len(ids) or set(ids)!={m[1] for m in members}:
            raise groups.GroupConflict('Every current member needs exactly one allocation slot.')
        if len(slots)>4 or sum(s['quantity'] for s in slots)>20:
            return {'status':'UNSUPPORTED','reason':'existing_solver_capacity','authorization':'NOT_GRANTED','group_revision':group[1]}
        original={};original_assignment=[];original_quantities=[];all_have_one=True
        users_by_member={m[1]:m[0] for m in members}
        for slot in slots:
            selected=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,users_by_member[slot['member_id']])).fetchall()
            if len(selected)>1:return {'status':'UNSUPPORTED','reason':'multiple_selections_per_member','authorization':'NOT_GRANTED','group_revision':group[1]}
            if selected:
                dish,quantity,locked=selected[0];original[dish]=original.get(dish,0)+quantity
                original_assignment.append(dish);original_quantities.append(quantity)
                if locked and (dish not in slot['candidates'] or slot['quantity']!=quantity):
                    return {'status':'NO_VERIFIED_ALLOCATION','reason':'locked_selection','authorization':'NOT_GRANTED','group_revision':group[1]}
            else:all_have_one=False
        # The host's restrictions apply to their own slot via the independent
        # verifier, not to other participants. The aggregate is only the shared
        # budget and same-restaurant rule enforced by the existing solver.
        user=commerce.profile(db,uid);user={**user,'diet':'nonveg','allergens':[],'budget':10000000}
        conf=commerce.settings(db,uid);conf={**conf,'request_diet':None,'request_allergens':[],
            'budget_paise':group[2] if group[2] is not None else 1_000_000_000,'per_item_budget_paise':None,
            'spice_required':False,'min_spice_level':None,'max_spice_level':None,'max_eta_minutes':None}
        restaurants=commerce.catalog(db)
        def verify_choice(choice):
            return group_allocation_verifier.verify_in_transaction(db,uid,group_id,expected_revision,slots,choice,catalog=restaurants)
        result=planning.plan_basket(user,conf,restaurants,[s['candidates'] for s in slots],
            max_combinations=max_combinations,quantities=[s['quantity'] for s in slots],slot_validator=verify_choice,
            original=original if all_have_one else None,original_assignment=original_assignment if all_have_one else None,
            original_quantities=original_quantities if all_have_one else None,return_alternatives=all_have_one)
        output={'status':result['status'],'bindings':group_allocation_verifier.current_bindings(db,uid,group_id,expected_revision),
                'group_revision':group[1],'catalog_revision':catalog_revision.current(db),
                'solver_contract':result['solver_contract'],'authorization':'NOT_GRANTED','checkout_available':False}
        if result['status']=='FEASIBLE':
            # Independently rerun verification before returning the selected basket.
            check=verify_choice(result['slot_assignments'])
            if check['status']!='VERIFIED':return {**output,'status':'UNKNOWN','reason':'independent_verification_failed'}
            output['independent_verification']='VERIFIED'
            output['subtotal_paise']=check['subtotal_paise']
            output['assignments']=[{'member_id':s['member_id'],'dish_id':d,'quantity':s['quantity']} for s,d in zip(slots,result['slot_assignments'])]
            alternatives=[];seen={tuple(result['slot_assignments'])}
            def append_alternative(choice,objectives):
                identity=tuple(choice)
                if identity in seen:return
                seen.add(identity)
                verification=verify_choice(choice)
                if verification['status']!='VERIFIED':return
                alternatives.append({'objectives':objectives,
                    'assignments':[{'member_id':slot['member_id'],'dish_id':dish,'quantity':slot['quantity']} for slot,dish in zip(slots,choice)],
                    'subtotal_paise':verification['subtotal_paise']})
            for candidate in result.get('alternatives',[]):append_alternative(candidate['slot_assignments'],candidate['objectives'])
            # Existing solver alternatives require an original basket. For new
            # groups, independently verify single-slot alternatives as well;
            # this is explicitly not an exhaustive multi-change comparison.
            for index,slot in enumerate(slots):
                for candidate in sorted(set(slot['candidates'])):
                    choice=list(result['slot_assignments']);choice[index]=candidate
                    append_alternative(choice,['single_slot_verified_alternative'])
            output['alternatives']=alternatives[:20]
            output['alternative_scope']='solver_objectives_and_single_slot_changes' if all_have_one else 'single_slot_changes_only'
            output['alternatives_truncated']=len(alternatives)>20
        return output
