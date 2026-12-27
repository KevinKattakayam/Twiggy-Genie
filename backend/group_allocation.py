"""Bounded group allocation using the existing solver and an independent verifier.

Returns proposals for review only. No selections, cart, orders or approvals are
modified. Candidate pools are explicitly caller supplied and not exhaustive.
"""
from contextlib import closing
from backend import catalog_revision, collaborative_groups as groups, commerce, group_allocation_verifier, planning
from backend.dev_api import connect


def _bounded_assignment(selected,indexes,slots):
    """Find a complete matching while forbidding incompatible locked choices.

    Unlocked rows prefer compatible slots, but this bounded matching does not
    claim to optimize over all possible mappings of old selections to slots.
    """
    owners={}
    def place(row,seen):
        dish,quantity,locked=selected[row]
        compatible=[i for i in indexes if dish in slots[i]['candidates'] and slots[i]['quantity']==quantity]
        candidates=compatible if locked else compatible+[i for i in indexes if i not in compatible]
        for i in candidates:
            if i in seen:continue
            seen.add(i)
            if i not in owners or place(owners[i],seen):
                owners[i]=row
                return True
        return False
    for row in sorted(range(len(selected)),key=lambda i:(not selected[i][2],i)):
        if not place(row,set()):return None
    positions=[None]*len(selected)
    for index,row in owners.items():positions[row]=index
    return tuple(positions)


def plan(path,uid,group_id,expected_revision,slots,*,max_combinations=1000,_repair=False,bearer_digest=None):
    if (not isinstance(slots,list) or not slots or len(slots)>20 or type(max_combinations) is not int
            or not 1<=max_combinations<=1000):raise groups.GroupConflict('Invalid group allocation request.')
    for slot in slots:
        if (not isinstance(slot,dict) or set(slot)!={'member_id','quantity','candidates'}
                or not isinstance(slot['member_id'],str) or type(slot['quantity']) is not int or not 1<=slot['quantity']<=20
                or not isinstance(slot['candidates'],list) or not 1<=len(slot['candidates'])<=20
                or any(not isinstance(x,str) or not 1<=len(x)<=120 for x in slot['candidates'])):
            raise groups.GroupConflict('Invalid group allocation request.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);group=groups._group(db,uid,group_id,expected_revision,host=True)
        members=db.execute('SELECT user_id,member_id FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
        ids=[s['member_id'] for s in slots]
        if set(ids)!={m[1] for m in members}:
            raise groups.GroupConflict('Every current member needs at least one allocation slot.')
        if len(slots)>20 or sum(s['quantity'] for s in slots)>20:
            return {'status':'UNSUPPORTED','reason':'existing_solver_capacity','authorization':'NOT_GRANTED','group_revision':group[1]}
        from itertools import permutations
        original={};original_assignment=[None]*len(slots);original_quantities=[s['quantity'] for s in slots];all_have_one=True;previous={};matching_heuristic=False;multiple_original_slots=False
        users_by_member={m[1]:m[0] for m in members}
        for member_id,member_uid in users_by_member.items():
            indexes=[i for i,slot in enumerate(slots) if slot['member_id']==member_id]
            selected=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall()
            multiple_original_slots=multiple_original_slots or (len(indexes)>1 and bool(selected))
            if len(selected)>len(indexes):return {'status':'UNSUPPORTED','reason':'multiple_selections_per_member','authorization':'NOT_GRANTED','group_revision':group[1]}
            if len(selected)!=len(indexes):all_have_one=False
            for dish,quantity,_ in selected:original[dish]=original.get(dish,0)+quantity
            # Match existing locked choices to compatible slots before scoring
            # preservation. Never infer that an unmatched lock may be removed.
            positions=None
            if len(indexes)<=6:
                possible=[]
                for candidate_positions in permutations(indexes,len(selected)):
                    if any(locked and (dish not in slots[i]['candidates'] or slots[i]['quantity']!=quantity)
                           for (dish,quantity,locked),i in zip(selected,candidate_positions)):continue
                    score=sum(dish in slots[i]['candidates'] and slots[i]['quantity']==quantity for (dish,quantity,_),i in zip(selected,candidate_positions))
                    possible.append((score,candidate_positions))
                if possible:_,positions=max(possible,key=lambda x:(x[0],tuple(-i for i in x[1])))
            else:
                matching_heuristic=matching_heuristic or bool(selected)
                positions=_bounded_assignment(selected,indexes,slots)
            if selected and positions is None:
                return {'status':'NO_VERIFIED_ALLOCATION','reason':'locked_selection','authorization':'NOT_GRANTED','group_revision':group[1]}
            if selected:
                for (dish,quantity,locked),index in zip(selected,positions):
                    previous[index]={'dish_id':dish,'quantity':quantity,'locked':bool(locked)}
                    original_assignment[index]=dish;original_quantities[index]=quantity
        if _repair and not previous:
            return {'status':'NO_PRIOR_SELECTIONS','authorization':'NOT_GRANTED','group_revision':group[1]}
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
            original=original if all_have_one or _repair else None,original_assignment=original_assignment if all_have_one or _repair else None,
            original_quantities=original_quantities if all_have_one or _repair else None,return_alternatives=all_have_one or _repair,
            hybrid=len(slots)>4,max_slots=20,multiple_restaurants=groups.multiple_restaurants(db,group_id))
        output={'status':result['status'],'bindings':group_allocation_verifier.current_bindings(db,uid,group_id,expected_revision),
                'group_revision':group[1],'catalog_revision':catalog_revision.current(db),
                'solver_contract':result['solver_contract'],'authorization':'NOT_GRANTED','checkout_available':False}
        matching_not_global=multiple_original_slots and (all_have_one or _repair)
        if matching_not_global:
            output['solver_contract']['original_slot_matching']=('BOUNDED_HEURISTIC_NOT_GLOBALLY_OPTIMIZED' if matching_heuristic else 'COMPATIBILITY_MATCHING_NOT_GLOBALLY_OPTIMIZED')
            if output['solver_contract']['optimality_scope']=='DECLARED_SPACE_ONLY':
                output['solver_contract']['optimality_scope']='FIXED_SLOT_MAPPING_ONLY'
        if _repair and result['status']!='FEASIBLE':
            # Counts are observed solver rejection categories, not a proven
            # minimal conflict or a reason to relax another person's policy.
            output['repair_conflicts']={'observed_rejections':result.get('conflicts',{}),
                'search_complete':bool(result.get('search_complete')),
                'missing_evidence':bool(result.get('missing_evidence')),
                'scope':'DECLARED_CANDIDATE_POOL_ONLY'}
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
            output['alternative_scope']='solver_objectives_and_single_slot_changes' if all_have_one or _repair else 'single_slot_changes_only'
            output['alternatives_truncated']=len(alternatives)>20
            if _repair:
                from collections import Counter
                from backend.policy import valid_price
                indexed={d['id']:d for restaurant in restaurants for d in restaurant['dishes']}
                occurrences=Counter(d['id'] for restaurant in restaurants for d in restaurant['dishes'])
                before_total=0
                for old in previous.values():
                    dish=indexed.get(old['dish_id'])
                    if occurrences.get(old['dish_id'])!=1 or not dish or not valid_price(dish):
                        before_total=None;break
                    before_total+=dish['price_paise']*old['quantity']
                changes=[]
                for index,(slot,dish_id) in enumerate(zip(slots,result['slot_assignments'])):
                    before=previous.get(index)
                    after={'dish_id':dish_id,'quantity':slot['quantity']}
                    preserved=bool(before and before['dish_id']==dish_id and before['quantity']==slot['quantity'])
                    changes.append({'member_id':slot['member_id'],'before':before,'after':after,
                                    'outcome':'PRESERVED' if preserved else 'REPLACED' if before else 'NEW_SELECTION'})
                output['repair_review']={'changes':changes,'current_listed_before_subtotal_paise':before_total,
                    'proposed_subtotal_paise':check['subtotal_paise'],
                    'current_listed_subtotal_delta_paise':None if before_total is None else check['subtotal_paise']-before_total,
                    'price_basis':'CURRENT_LISTINGS_NOT_HISTORICAL',
                    'minimum_change_proven':bool(result.get('minimum_change_proven')) and not matching_not_global,
                    'minimum_change_scope':'DECLARED_CANDIDATE_POOL_ONLY',
                    'objective':'lexicographic changed assigned portions, aggregate quantity changes, listed similarity and subtotal',
                    'authorization':'NOT_GRANTED',
                    'limitation':'This calculation does not approve changes; removed-member history is not reconstructed.'}
        return output


def repair(path,uid,group_id,expected_revision,slots,*,max_combinations=1000,bearer_digest=None):
    """Read-only repair review using the bounded solver and current-state verifier.

    At least one explicit slot per member; supports up to 20 slots and portions.
    Captured bindings must be reverified before any later consequential action.
    This function does not apply choices or grant participant/checkout approval.
    """
    return plan(path,uid,group_id,expected_revision,slots,max_combinations=max_combinations,_repair=True,bearer_digest=bearer_digest)


def automatic_repair(path,uid,group_id,expected_revision,*,bearer_digest=None):
    """Discover bounded candidate pools for existing individual selections.

    No food is invented for a participant without a saved selection. The
    existing solver and independent verifier produce a non-authorizing proposal;
    an active shared basket will need fresh combined review after application.
    """
    from backend import proactive_repair, proposals
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,expected_revision,host=True)
        members=db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
        restaurants=commerce.catalog(db);revision=catalog_revision.current(db)
        if revision is None:
            raise groups.GroupConflict('Catalog revision is unavailable.')
        active=bool(db.execute('SELECT 1 FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone())
        slots=[];truncated=False;uncertain=False;checked=0
        limit=max(1,proposals.targeted_candidate_limit()//max(1,len(members)))
        for member_uid,member_id,budget in members:
            try:
                user,conf,required_quantity,cuisine=groups._effective_policy(db,member_uid,budget,group_id)
            except commerce.Rejected:
                return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_requires_review','authorization':'NOT_GRANTED'}
            selected=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall()
            if not selected:
                return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_has_no_selection','authorization':'NOT_GRANTED'}
            desired=[quantity for _,quantity,_ in selected]
            if required_quantity is not None and required_quantity!=sum(desired):
                adjustable=[index for index,(_,_,locked) in enumerate(selected) if not locked]
                if active or len(adjustable)!=1:
                    return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_quantity_allocation_requires_review','authorization':'NOT_GRANTED'}
                index=adjustable[0]
                desired[index]+=required_quantity-sum(desired)
                if desired[index]<1:
                    return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_quantity_allocation_requires_review','authorization':'NOT_GRANTED'}
            original=[dish for dish,_,_ in selected]
            member_slots=[{'quantity':quantity,'locked':bool(locked),'dish_id':dish}
                          for (dish,_,locked),quantity in zip(selected,desired)]
            pools,discovery=proactive_repair.discover_meal_candidates(
                user,conf,restaurants,member_slots,original,max_checks=limit,preferred_cuisine=cuisine)
            checked+=discovery['checked']
            truncated|=discovery['truncated']
            uncertain|=discovery['missing_evidence']
            for quantity,pool in zip(desired,pools):
                slots.append({'member_id':member_id,'quantity':quantity,'candidates':pool})
        if len(slots)>20 or sum(slot['quantity'] for slot in slots)>20:
            return {'status':'UNSUPPORTED','reason':'existing_solver_capacity','authorization':'NOT_GRANTED'}
    result=repair(path,uid,group_id,expected_revision,slots,bearer_digest=bearer_digest)
    if result.get('catalog_revision')!=revision:
        raise groups.GroupConflict('Catalog changed. Request a new repair.')
    result.update(slots=slots,discovery_scope='BOUNDED_CURRENT_CATALOG',discovery_checks=checked,
                  catalog_exhaustive=not (truncated or uncertain),
                  shared_basket_requires_fresh_review=active)
    if result.get('status')=='INFEASIBLE' and (truncated or uncertain):result['status']='NO_VERIFIED_ALLOCATION'
    return result
