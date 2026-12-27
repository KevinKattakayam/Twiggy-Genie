"""Revision-bound, non-authorizing shared-dish quotes for collaborative groups.

Shares are customer-supplied integer weights for allocating cost, not measured
serving sizes. This module does not change selections or authorize checkout.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import time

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


def verified_quantity(required, selected_units, has_fractional_share):
    """Cost weights do not establish how many purchased units a member receives."""
    return required is None or (type(required) is int and 1 <= required <= 20
                                and not has_fractional_share and selected_units == required)


def quote(path,uid,group_id,expected_revision,dish_id,quantity,shares,*,expected_bindings=None,bearer_digest=None):
    """Return a non-authorizing quote against a locked authoritative state."""
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        return _quote_in_transaction(db,uid,group_id,expected_revision,dish_id,quantity,shares,expected_bindings=expected_bindings)


def _quote_in_transaction(db,uid,group_id,expected_revision,dish_id,quantity,shares,*,expected_bindings=None):
    if not db.in_transaction: raise groups.GroupConflict('Transaction required.')
    if not isinstance(dish_id,str) or not 1<=len(dish_id)<=120 or type(quantity) is not int or not 1<=quantity<=20:
        raise groups.GroupConflict('Invalid shared dish.')
    allocate_cost(0,shares)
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
            if effective['status']!='READY' or not verified_quantity(
                    effective['quantity'],sum(qty for _,qty in selected),member_id in by_member):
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

# A quote never becomes order authority. These reviews persist a participant's
# approval of the precise quote while checkout integration remains outstanding.
SHARED_REVIEW_TTL = 600


def _review_state(db,uid,group_id,review_id,now,*,host=False):
    groups._id(group_id);groups._id(review_id)
    member=db.execute('SELECT role,member_id,selection_revision FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
    row=db.execute('''SELECT host_user_id,group_revision,quote_id,quote_json,state,expires_at
                      FROM group_shared_reviews_v1 WHERE group_id=? AND review_id=?''',(group_id,review_id)).fetchone()
    if not member or not row or (host and member[0]!='HOST') or row[4]!='PREPARED' or now>=row[5]:
        raise groups.GroupConflict('Shared-dish review is unavailable or expired.')
    try:
        payload=json.loads(row[3]);groups._group(db,row[0],group_id,row[1],host=True)
        shares=[{'member_id':s['member_id'],'weight':s['weight']} for s in payload['shares']]
        current=_quote_in_transaction(db,row[0],group_id,row[1],payload['dish_id'],payload['quantity'],shares,expected_bindings=payload['bindings'])
        replacement=payload.get('replacement')
        if replacement:
            prior=db.execute('SELECT quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=? AND active=1',(group_id,replacement['selection_id'])).fetchone()
            if not prior or _replacement_details(replacement['selection_id'],json.loads(prior[0]))!=replacement:raise ValueError('Previous selection changed')
        if current['status']!='VERIFIED_QUOTE' or current['quote_id']!=row[2] or current!={k:v for k,v in payload.items() if k!='replacement'}:
            raise ValueError('Quote changed')
    except (ValueError,KeyError,TypeError,groups.GroupConflict):
        raise groups.GroupConflict('Shared-dish review is stale. Request a new quote.') from None
    return member,row,payload


def propose(path,uid,group_id,expected_revision,dish_id,quantity,shares,quote_id,bindings,*,bearer_digest=None,now=None):
    import secrets,time
    stamp=time.time() if now is None else now
    if not isinstance(quote_id,str) or len(quote_id)!=64 or not isinstance(bindings,dict):
        raise groups.GroupConflict('Quote is unavailable.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        current=_quote_in_transaction(db,uid,group_id,expected_revision,dish_id,quantity,shares,expected_bindings=bindings)
        if current['status']!='VERIFIED_QUOTE' or current['quote_id']!=quote_id:
            raise groups.GroupConflict('Quote changed. Review it again.')
        if db.execute("SELECT count(*) FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:
            raise groups.GroupConflict('Too many pending shared-dish reviews.')
        review=secrets.token_urlsafe(24)
        db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                   (review,group_id,uid,expected_revision,quote_id,json.dumps(current,sort_keys=True,separators=(',',':'),ensure_ascii=False),'PREPARED',stamp+SHARED_REVIEW_TTL,stamp))
        return {'review_id':review,'status':'PREPARED','expires_at':stamp+SHARED_REVIEW_TTL,
                'checkout_supported':False,'checkout_authorization':'NOT_GRANTED'}


def _replacement_details(selection_id,payload):
    return {'selection_id':selection_id,'dish_id':payload['dish_id'],'quantity':payload['quantity'],
            'subtotal_paise':payload['subtotal_paise'],'shares':payload['shares']}


def _affected_members(payload):
    affected={s['member_id'] for s in payload['shares']}
    if payload.get('replacement'):affected.update(s['member_id'] for s in payload['replacement']['shares'])
    return affected


def propose_replacement(path,uid,group_id,expected_revision,selection_id,dish_id,quantity,shares,quote_id,bindings,*,bearer_digest=None,now=None):
    """Create a review that explicitly binds both old and proposed selections."""
    import secrets,time
    stamp=time.time() if now is None else now
    groups._id(selection_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        prior=db.execute('SELECT quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=? AND active=1',(group_id,selection_id)).fetchone()
        if not prior:raise groups.GroupConflict('Shared selection unavailable.')
        try:old=_replacement_details(selection_id,json.loads(prior[0]))
        except (ValueError,KeyError,TypeError):raise groups.GroupConflict('Previous selection needs reconciliation.') from None
        current=_quote_in_transaction(db,uid,group_id,expected_revision,dish_id,quantity,shares,expected_bindings=bindings)
        if current.get('status')!='VERIFIED_QUOTE' or current.get('quote_id')!=quote_id:
            raise groups.GroupConflict('Quote changed. Review it again.')
        current_members={member_id for member_id, in db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=?',(group_id,))}
        if not {s['member_id'] for s in old['shares']}<=current_members:
            raise groups.GroupConflict('Previous participants are unavailable to review the change.')
        if db.execute("SELECT count(*) FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:
            raise groups.GroupConflict('Too many pending shared-dish reviews.')
        review=secrets.token_urlsafe(24);current['replacement']=old
        db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                   (review,group_id,uid,expected_revision,quote_id,json.dumps(current,sort_keys=True,separators=(',',':'),ensure_ascii=False),'PREPARED',stamp+SHARED_REVIEW_TTL,stamp))
        return {'review_id':review,'status':'PREPARED','expires_at':stamp+SHARED_REVIEW_TTL,'checkout_supported':False,'checkout_authorization':'NOT_GRANTED'}


def inspect_review(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    import time
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        member,row,payload=_review_state(db,uid,group_id,review_id,stamp)
        approved={m for m, in db.execute('SELECT member_id FROM group_shared_review_approvals_v1 WHERE review_id=?',(review_id,)).fetchall()}
        shares=[{**s,'approved':s['member_id'] in approved,'mine':s['member_id']==member[1]} for s in payload['shares']]
        for previous in (payload.get('replacement') or {}).get('shares',[]):
            if previous['member_id'] not in {share['member_id'] for share in shares}:
                shares.append({'member_id':previous['member_id'],'weight':0,'cost_paise':0,'approved':previous['member_id'] in approved,'mine':previous['member_id']==member[1]})
        replacement=payload.get('replacement');old_share=next((s for s in replacement['shares'] if s['member_id']==member[1]),None) if replacement else None
        return {'review_id':review_id,'status':'PREPARED','dish_id':payload['dish_id'],'quantity':payload['quantity'],
                'unit_price_paise':payload['unit_price_paise'],'subtotal_paise':payload['subtotal_paise'],
                'proposed_group_subtotal_paise':payload['proposed_group_subtotal_paise'],'shares':shares,
                'approval_required':any(s['mine'] and not s['approved'] for s in shares),
                'all_approved':all(s['approved'] for s in shares),'expires_at':row[5],
                'portion_semantics':payload['portion_semantics'],'checkout_supported':False,'checkout_authorization':'NOT_GRANTED',
                'replacement':{'selection_id':replacement['selection_id'],'dish_id':replacement['dish_id'],'quantity':replacement['quantity'],
                               'subtotal_paise':replacement['subtotal_paise'],'my_cost_paise':old_share['cost_paise'] if old_share else None} if replacement else None}


def approve_review(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    import time
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        member,row,payload=_review_state(db,uid,group_id,review_id,stamp)
        if member[1] not in _affected_members(payload):
            raise groups.GroupConflict('No personal share requires your approval.')
        db.execute('INSERT OR IGNORE INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',
                   (review_id,member[1],uid,member[2],stamp))
        return {'status':'APPROVED','review_id':review_id,'checkout_supported':False,'checkout_authorization':'NOT_GRANTED'}


def list_reviews(path,uid,group_id,*,bearer_digest=None,now=None):
    import time
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);groups._group(db,uid,group_id)
        rows=db.execute("SELECT review_id FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>? AND json_extract(quote_json,'$.schema') IS NULL ORDER BY created_at DESC LIMIT 10",(group_id,stamp)).fetchall()
        return {'review_ids':[r[0] for r in rows]}


def withdraw_review(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,host=True);groups._id(review_id)
        if db.execute("UPDATE group_shared_reviews_v1 SET state='WITHDRAWN' WHERE review_id=? AND group_id=? AND state='PREPARED'",(review_id,group_id)).rowcount!=1:
            raise groups.GroupConflict('Shared-dish review is unavailable.')
        return {'status':'WITHDRAWN','review_id':review_id,'checkout_authorization':'NOT_GRANTED'}


def revoke_approval(path,uid,group_id,review_id,*,bearer_digest=None):
    """A participant can withdraw their own review even if it has gone stale."""
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id);groups._id(review_id)
        row=db.execute('SELECT 1 FROM group_shared_reviews_v1 WHERE group_id=? AND review_id=?',(group_id,review_id)).fetchone()
        if not row:raise groups.GroupConflict('Shared-dish review is unavailable.')
        member=db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',
                          (group_id,uid)).fetchone()[0]
        derived={}
        for child,raw in db.execute("""SELECT review_id,quote_json FROM group_shared_reviews_v1
            WHERE group_id=? AND state='PREPARED' AND expires_at>?""",(group_id,time.time())).fetchall():
            try:
                source=json.loads(raw).get('departure_consent',{})
                if member in source.get('members',[]):
                    derived.setdefault(source['source_review_id'],[]).append(child)
            except (ValueError,TypeError,KeyError,AttributeError):
                continue
        pending=[review_id];seen=set();changed=0
        while pending:
            current=pending.pop()
            if current in seen:
                continue
            seen.add(current)
            changed+=db.execute('DELETE FROM group_shared_review_approvals_v1 WHERE review_id=? AND user_id=?',
                                (current,uid)).rowcount
            db.execute('DELETE FROM group_shared_consent_scope_v1 WHERE review_id=? AND member_id=?',(current,member))
            pending.extend(derived.get(current,[]))
        return {'status':'REVOKED','review_id':review_id,'changed':bool(changed),'checkout_authorization':'NOT_GRANTED'}


def propose_whole_units(path,uid,bearer,group_id,expected_revision,dish_id,quantity,shares,quote_id,bindings,*,now=None):
    """Create an ordinary reviewed group proposal for complete catalog units.

    Each positive weight means that many whole purchased units; these are not
    nutritional portions. The units must sum exactly to quantity. The proposal
    preserves all existing selections and uses the existing independently
    verified approval, application, checkout and receipt path.
    """
    import time
    stamp=time.time() if now is None else now
    if (not isinstance(shares,list) or any(not isinstance(s,dict) or set(s)!={'member_id','weight'} or type(s['weight']) is not int for s in shares)
        or type(quantity) is not int or sum(s['weight'] for s in shares)!=quantity):
        raise groups.GroupConflict('Whole-unit allocations must exactly equal the quantity.')
    if not isinstance(quote_id,str) or len(quote_id)!=64 or not isinstance(bindings,dict):
        raise groups.GroupConflict('Quote unavailable.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');group_proposals._actor(db,uid,bearer)
        quoted=_quote_in_transaction(db,uid,group_id,expected_revision,dish_id,quantity,shares,expected_bindings=bindings)
        if quoted.get('status')!='VERIFIED_QUOTE' or quoted.get('quote_id')!=quote_id:
            raise groups.GroupConflict('Quote changed. Review it again.')
        if any(s['cost_paise']!=s['weight']*quoted['unit_price_paise'] for s in quoted['shares']):
            raise groups.GroupConflict('Whole-unit costs do not reconcile.')
        increments={s['member_id']:s['weight'] for s in shares}
        slots=[];assignment=[]
        members=db.execute('SELECT user_id,member_id FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
        for member_uid,member_id in members:
            current=dict(db.execute('SELECT dish_id,quantity FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall())
            if member_id in increments:current[dish_id]=current.get(dish_id,0)+increments[member_id]
            for chosen,qty in sorted(current.items()):
                slots.append({'member_id':member_id,'quantity':qty,'candidates':[chosen]});assignment.append(chosen)
        verifier_bindings=group_allocation_verifier.current_bindings(db,uid,group_id,expected_revision)
        encoded={'slots':slots,'assignment':assignment,'bindings':verifier_bindings}
        digest=sha256(group_proposals._canonical(encoded).encode()).hexdigest()
        prior=db.execute("""SELECT proposal_id FROM group_proposals_v1 WHERE group_id=? AND host_user_id=? AND group_revision=?
                            AND request_hash=? AND state='PREPARED' AND expires_at>? ORDER BY created_at LIMIT 1""",
                         (group_id,uid,expected_revision,digest,stamp)).fetchone()
        if prior:
            row=group_proposals._state(db,uid,group_id,prior[0],host=True,now=stamp)
            checked_slots,checked_assignment,checked=group_proposals._validate(db,uid,group_id,row)
            changes=group_proposals._changes(db,group_id,checked_slots,checked_assignment)
            result={'proposal_id':prior[0],'status':'PREPARED','expires_at':row[9],
                    'affected_members':len(changes),'subtotal_paise':checked['subtotal_paise'],
                    'checkout_authorization':'NOT_GRANTED','replayed':True}
        else:
            result={**group_proposals.create_in_transaction(db,uid,bearer,group_id,expected_revision,slots,assignment,verifier_bindings,now=stamp),'replayed':False}
        return {**result,'shared_dish_id':dish_id,'additional_quantity':quantity,
                'additional_subtotal_paise':quoted['subtotal_paise'],'unit_allocation':quoted['shares'],
                'portion_semantics':'WHOLE_CATALOG_UNITS_NOT_NUTRITIONAL_SERVINGS'}


def _fractional_current(db,group_id,host_uid,selection_revision,review_id,payload):
    try:
        shares=[{'member_id':s['member_id'],'weight':s['weight']} for s in payload['shares']]
        current=_quote_in_transaction(db,host_uid,group_id,selection_revision,payload['dish_id'],payload['quantity'],shares,expected_bindings=payload['bindings'])
        approvals=db.execute("""SELECT a.member_id,a.user_id,a.selection_revision,m.user_id,m.selection_revision
             FROM group_shared_review_approvals_v1 a LEFT JOIN collaborative_members_v1 m
             ON m.group_id=? AND m.member_id=a.member_id WHERE a.review_id=?""",(group_id,review_id)).fetchall()
        return (current=={k:v for k,v in payload.items() if k!='replacement'} and current.get('status')=='VERIFIED_QUOTE'
                and {a[0] for a in approvals}==_affected_members(payload)
                and all(a[1]==a[3] and a[2]==a[4] for a in approvals))
    except (groups.GroupConflict,ValueError,TypeError,KeyError):return False


def apply_fractional(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    """Apply a fully approved shared selection, without authorizing checkout.

    Until a fractional-aware checkout is available a group can keep one active
    selection. Existing checkout must fence this state; the host can remove it.
    """
    import secrets,time
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._id(review_id)
        prior=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
        if prior:
            group=groups._group(db,uid,group_id,host=True)
            if prior[1]!=review_id:raise groups.GroupConflict('Remove the active shared selection before applying another.')
            try:valid=group[1]==prior[2] and _fractional_current(db,group_id,uid,prior[2],review_id,json.loads(prior[3]))
            except (ValueError,TypeError,json.JSONDecodeError):valid=False
            if not valid:return {'status':'STALE','selection_id':prior[0],'checkout_authorization':'NOT_GRANTED'}
            return {'status':'APPLIED','selection_id':prior[0],'group_revision':prior[2],'replayed':True,'checkout_supported':True,'checkout_authorization':'NOT_GRANTED'}
        _,row,payload=_review_state(db,uid,group_id,review_id,stamp,host=True)
        if payload.get('replacement'):raise groups.GroupConflict('Use replacement application for this review.')
        expected={s['member_id'] for s in payload['shares']}
        approved=db.execute('''SELECT a.member_id,a.user_id,a.selection_revision,m.user_id,m.selection_revision
             FROM group_shared_review_approvals_v1 a LEFT JOIN collaborative_members_v1 m
             ON m.group_id=? AND m.member_id=a.member_id WHERE a.review_id=?''',(group_id,review_id)).fetchall()
        if ({a[0] for a in approved}!=expected or any(a[1]!=a[3] or a[2]!=a[4] for a in approved)):
            raise groups.GroupConflict('Every affected participant must approve the current share.')
        changed=db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[1])).rowcount
        if changed!=1:raise groups.GroupConflict('The group changed. Review again.')
        newrev=row[1]+1
        shares=[{'member_id':s['member_id'],'weight':s['weight']} for s in payload['shares']]
        refreshed=_quote_in_transaction(db,uid,group_id,newrev,payload['dish_id'],payload['quantity'],shares)
        fields=('dish_id','quantity','unit_price_paise','subtotal_paise','shares','existing_subtotal_paise','proposed_group_subtotal_paise')
        if refreshed.get('status')!='VERIFIED_QUOTE' or any(refreshed.get(k)!=payload.get(k) for k in fields):
            raise groups.GroupConflict('The shared selection changed. Review again.')
        selection=secrets.token_urlsafe(24)
        db.execute('INSERT INTO group_fractional_selections_v1(selection_id,group_id,review_id,group_revision,quote_json,created_at) VALUES(?,?,?,?,?,?)',
                   (selection,group_id,review_id,newrev,json.dumps(refreshed,sort_keys=True,separators=(',',':'),ensure_ascii=False),stamp))
        return {'status':'APPLIED','selection_id':selection,'group_revision':newrev,'replayed':False,
                'checkout_supported':True,'checkout_authorization':'NOT_GRANTED'}


def inspect_fractional(path,uid,group_id,*,bearer_digest=None):
    """Expose aggregate details and only the requesting member's allocation."""
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        group=groups._group(db,uid,group_id)
        member=db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
        row=db.execute('SELECT selection_id,group_revision,quote_json,review_id FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
        if not row:return {'status':'NONE'}
        try:
            payload=json.loads(row[2])
            valid=group[1]==row[1] and _fractional_current(db,group_id,group[0],row[1],row[3],payload)
        except (groups.GroupConflict,ValueError,TypeError,KeyError,json.JSONDecodeError):valid=False
        if not valid:return {'status':'STALE','selection_id':row[0],'checkout_authorization':'NOT_GRANTED'}
        own=next((s for s in payload['shares'] if s['member_id']==member[0]),None)
        return {'status':'ACTIVE','selection_id':row[0],'group_revision':row[1],'dish_id':payload['dish_id'],
                'quantity':payload['quantity'],'subtotal_paise':payload['subtotal_paise'],
                'my_share':{'weight':own['weight'],'cost_paise':own['cost_paise']} if own else None,
                'total_weight':sum(s['weight'] for s in payload['shares']),
                'portion_semantics':'DECLARED_COST_WEIGHTS_NOT_NUTRITIONAL_SERVINGS',
                'checkout_supported':True,'checkout_authorization':'NOT_GRANTED'}


def replace_fractional(path,uid,group_id,review_id,selection_id,*,bearer_digest=None,now=None):
    """Atomically replace one shared selection after every affected member reviews it.

    The previous selection is retained until every affected participant,
    including those removed from or added to the shared dish, has approved.
    """
    import secrets,time
    stamp=time.time() if now is None else now
    groups._id(review_id);groups._id(selection_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        prior=db.execute('SELECT quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=? AND active=1',(group_id,selection_id)).fetchone()
        if not prior:raise groups.GroupConflict('Shared selection is unavailable.')
        _,row,payload=_review_state(db,uid,group_id,review_id,stamp,host=True)
        if not payload.get('replacement') or payload['replacement']['selection_id']!=selection_id:
            raise groups.GroupConflict('Review does not authorize this replacement.')
        try:previous=json.loads(prior[0]);old_members={s['member_id'] for s in previous['shares']}
        except (ValueError,KeyError,TypeError):raise groups.GroupConflict('Previous selection needs reconciliation.') from None
        expected={s['member_id'] for s in payload['shares']}
        expected.update(old_members)
        approved=db.execute('''SELECT a.member_id,a.user_id,a.selection_revision,m.user_id,m.selection_revision
             FROM group_shared_review_approvals_v1 a LEFT JOIN collaborative_members_v1 m
             ON m.group_id=? AND m.member_id=a.member_id WHERE a.review_id=?''',(group_id,review_id)).fetchall()
        if {a[0] for a in approved}!=expected or any(a[1]!=a[3] or a[2]!=a[4] for a in approved):
            raise groups.GroupConflict('Every affected participant must approve the current share.')
        if db.execute('UPDATE group_fractional_selections_v1 SET active=0 WHERE group_id=? AND selection_id=? AND active=1',(group_id,selection_id)).rowcount!=1:
            raise groups.GroupConflict('Shared selection changed.')
        if db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[1])).rowcount!=1:
            raise groups.GroupConflict('The group changed. Review again.')
        newrev=row[1]+1
        shares=[{'member_id':s['member_id'],'weight':s['weight']} for s in payload['shares']]
        refreshed=_quote_in_transaction(db,uid,group_id,newrev,payload['dish_id'],payload['quantity'],shares)
        fields=('dish_id','quantity','unit_price_paise','subtotal_paise','shares','existing_subtotal_paise','proposed_group_subtotal_paise')
        if refreshed.get('status')!='VERIFIED_QUOTE' or any(refreshed.get(k)!=payload.get(k) for k in fields):
            raise groups.GroupConflict('The shared selection changed. Review again.')
        refreshed['replacement']=payload['replacement']
        new_id=secrets.token_urlsafe(24)
        db.execute('INSERT INTO group_fractional_selections_v1(selection_id,group_id,review_id,group_revision,quote_json,created_at) VALUES(?,?,?,?,?,?)',
                   (new_id,group_id,review_id,newrev,json.dumps(refreshed,sort_keys=True,separators=(',',':'),ensure_ascii=False),stamp))
        return {'status':'REPLACED','selection_id':new_id,'replaced_selection_id':selection_id,'group_revision':newrev,
                'checkout_supported':True,'checkout_authorization':'NOT_GRANTED'}


def remove_fractional(path,uid,group_id,expected_revision,selection_id,*,bearer_digest=None):
    """Host can resolve an active or stale fractional selection without checkout."""
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,expected_revision,host=True);groups._id(selection_id)
        if db.execute('SELECT 1 FROM group_shared_selection_locks_v1 WHERE group_id=? LIMIT 1',(group_id,)).fetchone():
            raise groups.GroupConflict('A participant must unlock the shared selection before removing the basket.')
        if db.execute('UPDATE group_fractional_selections_v1 SET active=0 WHERE group_id=? AND selection_id=? AND active=1',(group_id,selection_id)).rowcount!=1:
            raise groups.GroupConflict('Shared selection is unavailable.')
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'status':'REMOVED','group_revision':expected_revision+1,'checkout_authorization':'NOT_GRANTED'}
