"""Basket-scoped multi-dish planning with exact participant attribution.

Review contains the complete proposed shared basket and all affected members
approve that revision. A review is never checkout authority.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import heapq
import os
import secrets
import time
from backend import collaborative_groups as groups, commerce, group_shared_dishes as shared, intent_graph, request_intelligence
from backend.dev_api import connect

SCHEMA='SHARED_BASKET_V22'

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(value):return sha256(canonical(value).encode()).hexdigest()

def _locks(db,group_id):
    rows=db.execute('''SELECT selection_id,member_id,user_id,dish_id,quantity,weight,cost_paise,created_at
        FROM group_shared_selection_locks_v1 WHERE group_id=? ORDER BY selection_id,member_id''',(group_id,)).fetchall()
    return [{'selection_id':r[0],'member_id':r[1],'user_id':r[2],'dish_id':r[3],'quantity':r[4],
             'weight':r[5],'cost_paise':r[6],'created_at':r[7]} for r in rows]

def _locks_match(locks,items,members):
    identities={m[1]:m[0] for m in members};selected={i['selection_id']:i for i in items}
    for lock in locks:
        item=selected.get(lock['selection_id'])
        if identities.get(lock['member_id'])!=lock['user_id'] or not item:return False
        share=next((s for s in item['shares'] if s['member_id']==lock['member_id']),None)
        if (item['dish_id']!=lock['dish_id'] or item['quantity']!=lock['quantity'] or not share
            or share['weight']!=lock['weight'] or share['cost_paise']!=lock['cost_paise']):return False
    return True

def _compute(db,uid,group_id,revision,items,*,allow_empty=False):
    group=groups._group(db,uid,group_id,revision,host=True)
    if not isinstance(items,list) or len(items)>20 or (not items and not allow_empty):raise groups.GroupConflict('Choose one to twenty shared selections.')
    normalized=[];ids=set();members=db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
    totals=Counter();share_members=set();restaurants=set();bindings=None;personal_total=0;personal_counts=Counter()
    for item in items:
        if not isinstance(item,dict) or set(item)!={'selection_id','dish_id','quantity','shares'}:raise groups.GroupConflict('Invalid shared selection.')
        selection_id=groups._id(item['selection_id'])
        if selection_id in ids:raise groups.GroupConflict('Duplicate shared selection.')
        ids.add(selection_id)
        quote=shared._quote_in_transaction(db,uid,group_id,revision,item['dish_id'],item['quantity'],item['shares'])
        if quote.get('status')!='VERIFIED_QUOTE':raise groups.GroupConflict('A shared selection cannot be verified.')
        if bindings is not None and bindings!=quote['bindings']:raise groups.GroupConflict('Group facts changed.')
        bindings=quote['bindings'];personal_total=quote['existing_subtotal_paise']
        normalized.append({'selection_id':selection_id,'dish_id':quote['dish_id'],'quantity':quote['quantity'],
            'unit_price_paise':quote['unit_price_paise'],'subtotal_paise':quote['subtotal_paise'],'shares':quote['shares']})
        for cost in quote['shares']:
            share_members.add(cost['member_id'])
            totals[cost['member_id']]+=cost['cost_paise']
    catalog=commerce.catalog(db);counts=Counter(d['id'] for r in catalog for d in r['dishes']);index={d['id']:(r,d) for r in catalog for d in r['dishes']}
    physical=sum(i['quantity'] for i in normalized)
    for user_id,member_id,member_budget in members:
        selected=db.execute('SELECT dish_id,quantity FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,user_id)).fetchall()
        if any(counts[did]!=1 for did,_ in selected):raise groups.GroupConflict('Catalog facts unavailable.')
        if any(type(index[d][1].get('price_paise')) is not int or index[d][1]['price_paise']<0 for d,_ in selected):raise groups.GroupConflict('Catalog prices unavailable.')
        physical+=sum(q for _,q in selected);own_cost=sum(index[d][1]['price_paise']*q for d,q in selected)
        personal_counts.update(dict(selected))
        restaurants.update(index[d][0]['id'] for d,_ in selected)
        user=commerce.profile(db,user_id);conf=commerce.settings(db,user_id);own=groups._requirements(db,user_id,group_id)
        if own['revision']:
            state,_=groups._validated_requirements(own['values'],own['revision']);effective=request_intelligence.compose(user,conf,state)
            if effective['status']!='READY' or not shared.verified_quantity(
                    effective['quantity'],sum(q for _,q in selected),member_id in share_members):
                raise groups.GroupConflict('Participant requirements need review.')
            levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
            if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
            conf['request_allergens']=effective['allergens']
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):conf[field]=effective[field]
        budget=conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100
        if member_budget is not None:budget=min(budget,member_budget)
        if own_cost+totals[member_id]>budget:raise groups.GroupConflict('A participant budget would be exceeded.')
        if not normalized:
            from backend import allocation_verifier
            if selected and allocation_verifier.verify(user,{**conf,'budget_paise':10**15},catalog,
                [{'quantity':q,'requirements':{}} for _,q in selected],[d for d,_ in selected],
                allow_multiple_restaurants=groups.multiple_restaurants(db,group_id))['status']!='VERIFIED':
                raise groups.GroupConflict('Personal selections need current verification.')
            personal_total+=own_cost
    for item in normalized:
        if counts[item['dish_id']]!=1:raise groups.GroupConflict('Catalog facts unavailable.')
        restaurants.add(index[item['dish_id']][0]['id'])
    locks=_locks(db,group_id)
    if not _locks_match(locks,normalized,members):raise groups.GroupConflict('A locked shared selection or cost would change. Ask its owner to unlock it.')
    if physical>20:raise groups.GroupConflict('The basket exceeds the twenty purchased-unit limit.')
    if len(restaurants)>1 and not groups.multiple_restaurants(db,group_id):raise groups.GroupConflict('Multiple restaurants are not enabled.')
    if not normalized and physical==0:raise groups.GroupConflict('A basket needs at least one selection.')
    total=personal_total+sum(i['subtotal_paise'] for i in normalized)
    if group[2] is not None and total>group[2]:raise groups.GroupConflict('The shared budget would be exceeded.')
    personal_items=[{'dish_id':dish,'quantity':qty,'subtotal_paise':index[dish][1]['price_paise']*qty}
                    for dish,qty in sorted(personal_counts.items())]
    if sum(item['subtotal_paise'] for item in personal_items)!=personal_total:raise groups.GroupConflict('Personal items changed.')
    result={'schema':SCHEMA,'items':sorted(normalized,key=lambda x:x['selection_id']),'bindings':bindings,
            'personal_items':personal_items,'personal_subtotal_paise':personal_total,'total_paise':total}
    if not normalized:
        from backend import group_allocation_verifier,group_proposals
        result['bindings']={**group_allocation_verifier.current_bindings(db,uid,group_id,revision),
                            'account_fingerprint':group_proposals._fingerprint(db,group_id)}
        result['individual_only']=True
    if locks:result['locks']=locks
    return result

def _request_items(items):
    return [{'selection_id':i['selection_id'],'dish_id':i['dish_id'],'quantity':i['quantity'],
             'shares':[{'member_id':s['member_id'],'weight':s['weight']} for s in i['shares']]} for i in items]

def _active(db,group_id):
    return db.execute('SELECT selection_id,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()

def propose(path,uid,group_id,revision,items,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,revision,host=True)
        previous=_active(db,group_id);old_ids=set()
        if previous:
            try:
                old=json.loads(previous[1]);old_items=old['items'] if old.get('schema')==SCHEMA else [{**old,'selection_id':previous[0]}]
                old_ids={i['selection_id'] for i in old_items}
                former={share['member_id'] for item in old_items for share in item['shares']}
                current={member_id for member_id, in db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=?',(group_id,))}
                if not former<=current:raise groups.GroupConflict('Previous participants are unavailable to review the change.')
            except (ValueError,KeyError,TypeError):raise groups.GroupConflict('Existing selection needs reconciliation.') from None
        if not isinstance(items,list):raise groups.GroupConflict('Invalid shared basket.')
        request=[];seen=set()
        for raw in items:
            if not isinstance(raw,dict) or set(raw)!={'selection_id','dish_id','quantity','shares'}:raise groups.GroupConflict('Invalid shared basket.')
            ident=raw['selection_id']
            if ident is None:ident=secrets.token_urlsafe(24)
            elif ident not in old_ids:raise groups.GroupConflict('Selection identity unavailable.')
            if ident in seen:raise groups.GroupConflict('Duplicate shared selection.')
            seen.add(ident);request.append({**raw,'selection_id':ident})
        computed=_compute(db,uid,group_id,revision,request)
        evidence=capture_membership_consent(db,uid,group_id,revision,stamp) if previous else None
        if evidence:
            carried=review_allocation_change(db,uid,group_id,revision,previous,computed,stamp,evidence)
            if carried:
                return carried
        return _create_review(db,uid,group_id,revision,previous,computed,stamp)


def _create_review(db,uid,group_id,revision,previous,computed,stamp,*,departure=None,expires_at=None,obligations=None):
    payload={'schema':SCHEMA,'basket':computed,'previous':{'selection_id':previous[0],'digest':sha256(previous[1].encode()).hexdigest()} if previous else None}
    if obligations is None:
        obligations=repair_obligations(db,group_id,computed)
    if obligations:
        payload['repair_obligations']=obligations
        payload['repair_obligation_version']=2
    if departure:
        payload['departure_consent']=departure
    if db.execute("SELECT count(*) FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:raise groups.GroupConflict('Too many pending reviews.')
    review=secrets.token_urlsafe(24);fingerprint=digest(payload)
    expiry=stamp+shared.SHARED_REVIEW_TTL if expires_at is None else min(expires_at,stamp+shared.SHARED_REVIEW_TTL)
    db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',(review,group_id,uid,revision,fingerprint,canonical(payload),'PREPARED',expiry,stamp))
    return {'review_id':review,'status':'PREPARED','total_paise':computed['total_paise'],'checkout_authorization':'NOT_GRANTED'}


def carry_departure_consent(db,host,group_id,revision,member_id,*,host_removal,stamp):
    """Seed a fresh review inside the verified membership-change transaction."""
    from backend import group_mixed_basket as mixed
    previous=_active(db,group_id)
    if not previous:
        return None
    source=db.execute('''SELECT review_id,payload,payload_sha256,expires_at
        FROM group_mixed_reviews_v1 WHERE group_id=? AND basket_id=? AND result_revision=?
        AND state='COMMITTED' AND expires_at>?''',(group_id,previous[0],revision-1,stamp)).fetchone()
    if not source:
        return None
    source_id,raw,checksum,expiry=source
    try:
        payload=json.loads(raw)
        if (digest(payload)!=checksum or payload.get('departure_member_id')!=member_id
                or (payload.get('host_removal') is True)!=host_removal):
            return None
        saved=json.loads(previous[1])
        current=_compute(db,host,group_id,revision,_request_items(saved['items']),
                         allow_empty=saved.get('individual_only') is True)
        # Only membership and revision may differ in this transaction. The
        # new review binds current policy and every remaining member again.
        if {k:v for k,v in saved.items() if k!='bindings'} != {
                k:v for k,v in current.items() if k!='bindings'}:
            return None
        listings=mixed._consent_catalog(commerce.catalog(db))
        approvals=db.execute('''SELECT a.member_id,a.user_id,m.selection_revision
            FROM group_mixed_approvals_v1 a
            JOIN group_mixed_consent_scope_v1 s ON s.review_id=a.review_id AND s.member_id=a.member_id
            JOIN collaborative_members_v1 m ON m.group_id=? AND m.member_id=a.member_id AND m.user_id=a.user_id
            WHERE a.review_id=? AND a.payload_sha256=? AND s.scope='EQUIVALENT'
            AND a.selection_revision=m.selection_revision''',(group_id,source_id,checksum)).fetchall()
        eligible=[entry for entry in approvals if mixed.unchanged_departure_obligation(payload,entry[0],listings)]
        if not eligible:
            return None
        review=_create_review(db,host,group_id,revision,previous,current,stamp,expires_at=expiry,
            departure={'source_review_id':source_id,'source_payload_sha256':checksum,
                       'members':sorted(entry[0] for entry in eligible)})
    except (ValueError,TypeError,KeyError,groups.GroupConflict):
        return None
    store_equivalent_approvals(db,host,group_id,revision,review['review_id'],eligible,stamp)
    return review['review_id']


def capture_membership_consent(db,host,group_id,revision,stamp):
    active=db.execute('''SELECT b.selection_id,b.quote_json,r.review_id,r.quote_id,r.quote_json,r.expires_at
        FROM group_fractional_selections_v1 b JOIN group_shared_reviews_v1 r ON r.review_id=b.review_id
        WHERE b.group_id=? AND b.active=1 AND r.state='PREPARED' AND r.expires_at>?''',
        (group_id,stamp)).fetchone()
    if not active:
        return None
    selection,stored,source,checksum,raw,expiry=active
    group=groups._group(db,host,group_id,revision,host=True)
    approvals=db.execute('''SELECT a.member_id,a.user_id,a.selection_revision
        FROM group_shared_review_approvals_v1 a JOIN group_shared_consent_scope_v1 s
          ON a.review_id=s.review_id AND a.member_id=s.member_id WHERE a.review_id=?
          AND s.shared_budget_paise IS ? AND s.allow_multiple_restaurants=?''',
        (source,group[2],groups.multiple_restaurants(db,group_id))).fetchall()
    if not approvals:
        return None
    try:
        saved=json.loads(stored)
        payload=json.loads(raw)
        if digest(payload)!=checksum or saved.get('schema')!=SCHEMA:
            return None
        if {k:v for k,v in saved.items() if k!='bindings'} != {
                k:v for k,v in payload['basket'].items() if k!='bindings'}:
            return None
        computed=_compute(db,host,group_id,revision,_request_items(saved['items']),
                          allow_empty=saved.get('individual_only') is True)
        # An invitation increments the group revision. All other facts,
        # including account fingerprint and catalog revision, must be equal.
        saved['bindings']['group_revision']=revision
        if saved!=computed:
            return None
    except (ValueError,TypeError,KeyError,groups.GroupConflict):
        return None
    return selection,stored,saved,source,checksum,expiry,approvals


def seed_membership_consent(db,host,group_id,revision,stamp,evidence):
    if not evidence:
        return None
    selection,stored,saved,source,checksum,expiry,approvals=evidence
    try:
        current=_compute(db,host,group_id,revision,_request_items(saved['items']),
                         allow_empty=saved.get('individual_only') is True)
        if {k:v for k,v in saved.items() if k!='bindings'} != {k:v for k,v in current.items() if k!='bindings'}:
            return None
        members=set(db.execute('''SELECT member_id,user_id,selection_revision
            FROM collaborative_members_v1 WHERE group_id=?''',(group_id,)).fetchall())
        eligible=members.intersection(approvals)
        if not eligible:
            return None
        review=_create_review(db,host,group_id,revision,(selection,stored),current,stamp,expires_at=expiry,
            departure={'source_review_id':source,'source_payload_sha256':checksum,
                       'members':sorted(member for member,_,_ in eligible)})
    except (ValueError,TypeError,KeyError,groups.GroupConflict):
        return None
    store_equivalent_approvals(db,host,group_id,revision,review['review_id'],eligible,stamp)
    return review['review_id']


def store_equivalent_approvals(db,host,group_id,revision,review_id,eligible,stamp):
    """Keep the original opt-in on the new review, within its capped expiry."""
    group=groups._group(db,host,group_id,revision,host=True)
    multiple=groups.multiple_restaurants(db,group_id)
    db.executemany('INSERT INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',
                   [(review_id,member,uid,rev,stamp) for member,uid,rev in eligible])
    db.executemany('INSERT INTO group_shared_consent_scope_v1 VALUES(?,?,?,?)',
                   [(review_id,member,group[2],multiple) for member,_,_ in eligible])


def participant_shares(items,member_id):
    return {item['selection_id']:(
        item['dish_id'],item['quantity'],item['subtotal_paise'],
        sum(share['weight'] for share in item['shares']),own,
    ) for item in items for own in item['shares'] if own['member_id']==member_id}


def repair_obligations(db,group_id,quote,*,catalog=None,listings=None,before_members=None,version=2):
    """Bind each participant's obligation to authenticated review evidence."""
    from backend.group_mixed_basket import _consent_catalog
    if catalog is None:
        catalog=commerce.catalog(db)
    if listings is None:
        listings=_consent_catalog(catalog)
    partitions=Counter()
    for item in quote['items']+quote['personal_items']:
        listing=listings.get(item['dish_id'])
        if listing is None or type(listing[1]) is not int or listing[1]*item['quantity']!=item['subtotal_paise']:
            return {}
        partitions[listing[0]]+=item['subtotal_paise']
    restaurants={venue['id']:{field:venue.get(field) for field in ('city','latitude','longitude','open')}
                 for venue in catalog if venue['id'] in partitions}
    bindings={key:value for key,value in quote['bindings'].items()
              if key not in ('group_revision','catalog_revision')}
    if before_members is not None:
        bindings['members']=before_members
    membership={entry['member_id']:entry for entry in bindings['members']}
    facts=(intent_graph.catalog_facts(catalog,{item['dish_id'] for item in quote['items']+quote['personal_items']})
           if version==2 else {})
    result={}
    for uid,member,revision in db.execute('SELECT user_id,member_id,selection_revision FROM collaborative_members_v1 WHERE group_id=?',
                                          (group_id,)).fetchall():
        personal=db.execute("""SELECT dish_id,quantity,locked FROM collaborative_selections_v1
            WHERE group_id=? AND user_id=? ORDER BY dish_id""",(group_id,uid)).fetchall()
        shares=participant_shares(quote['items'],member)
        selections={entry[0] for entry in personal} | {share[0] for share in shares.values()}
        if not selections.issubset(listings):
            continue
        locks=[lock for lock in quote.get('locks',[])
               if lock['member_id']==member or lock['selection_id'] in shares]
        user=commerce.profile(db,uid)
        evidence={
            'identity':[uid,revision],'bindings':bindings,'personal':personal,'shares':shares,
            'locks':locks,'listings':{dish:listings[dish] for dish in selections},
            'restaurant_subtotals':partitions,'restaurants':restaurants,
            'delivery_address':user.get('address'),
        }
        if version==2:
            if not selections.issubset(facts) or any(facts[dish] is None for dish in selections):
                continue
            own_budget=db.execute('SELECT budget_paise FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',
                                  (group_id,uid)).fetchone()[0]
            evidence['bindings']={
                'participants':sorted(membership),'own':membership[member],
                'recovery_epoch':bindings.get('recovery_epoch'),
            }
            evidence['own_policy']={
                'account':user,'requirements':groups._requirements(db,uid,group_id),
                'order':commerce.settings(db,uid),'personal_budget_paise':own_budget,
            }
            evidence['listings']={dish:facts[dish] for dish in selections}
        result[member]=digest(evidence)
    return result


def repair_consent_source(db,host,group_id,revision,previous,stamp,*,active=True):
    source=db.execute("""SELECT r.review_id,r.quote_id,r.quote_json,r.expires_at
        FROM group_fractional_selections_v1 b JOIN group_shared_reviews_v1 r ON r.review_id=b.review_id
        WHERE b.selection_id=? AND b.group_id=? AND b.active=? AND r.state='PREPARED' AND r.expires_at>?""",
        (previous[0],group_id,int(active),stamp)).fetchone()
    if not source:
        return None
    review_id,checksum,raw,expiry=source
    try:
        payload=json.loads(raw)
        saved=json.loads(previous[1])
        if digest(payload)!=checksum or not payload.get('repair_obligations') or not all(
                saved.get(key)==value for key,value in payload['basket'].items() if key!='bindings'):
            return None
    except (ValueError,TypeError,KeyError):
        return None
    group=groups._group(db,host,group_id,revision,host=True)
    approvals=db.execute("""SELECT a.member_id,a.user_id,a.selection_revision
        FROM group_shared_review_approvals_v1 a JOIN group_shared_consent_scope_v1 s
          ON s.review_id=a.review_id AND s.member_id=a.member_id
        JOIN collaborative_members_v1 m ON m.group_id=? AND m.member_id=a.member_id
          AND m.user_id=a.user_id AND m.selection_revision=a.selection_revision
        WHERE a.review_id=? AND s.shared_budget_paise IS ? AND s.allow_multiple_restaurants=?""",
        (group_id,review_id,group[2],groups.multiple_restaurants(db,group_id))).fetchall()
    version=payload.get('repair_obligation_version',1)
    if type(version) is not int or version not in (1,2):
        return None
    return review_id,checksum,expiry,payload['repair_obligations'],approvals,version


def review_allocation_change(db,host,group_id,revision,previous,current,stamp,evidence):
    _,_,saved,source,checksum,expiry,approvals=evidence
    # The only permitted difference here is who pays for already approved
    # purchases. Catalog, policies, aggregate cost and all locks must match.
    def purchases(items):
        return [{key:value for key,value in item.items() if key!='shares'} for item in items]

    if ({key:value for key,value in saved.items() if key!='items'}!=
            {key:value for key,value in current.items() if key!='items'}
            or purchases(saved['items'])!=purchases(current['items'])):
        return None
    eligible=[entry for entry in approvals
              if participant_shares(saved['items'],entry[0])==participant_shares(current['items'],entry[0])]
    if not eligible:
        return None
    review=_create_review(db,host,group_id,revision,previous,current,stamp,expires_at=expiry,
        departure={'source_review_id':source,'source_payload_sha256':checksum,
                   'members':sorted(entry[0] for entry in eligible)})
    store_equivalent_approvals(db,host,group_id,revision,review['review_id'],eligible,stamp)
    return review


def rereview_current(path,uid,group_id,revision,*,bearer_digest=None,now=None):
    """Recheck the saved complete basket after membership or fact changes.

    Existing quantities and weights are copied as historical inputs, then
    independently requoted. This creates a new review, never an approval.
    """
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,revision,host=True)
        previous=_active(db,group_id)
        if not previous:raise groups.GroupConflict('An active shared basket is required.')
        try:
            saved=json.loads(previous[1])
            if saved.get('schema')!=SCHEMA:raise ValueError()
            items=_request_items(saved['items'])
            current={member for member, in db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=?',(group_id,))}
            if any(share['member_id'] not in current for item in items for share in item['shares']):raise ValueError()
            computed=_compute(db,uid,group_id,revision,items,allow_empty=saved.get('individual_only') is True)
            candidates=db.execute('''SELECT review_id,quote_json FROM group_shared_reviews_v1
                WHERE group_id=? AND group_revision=? AND state='PREPARED' AND expires_at>?''',
                (group_id,revision,stamp)).fetchall()
            for review_id,raw in candidates:
                candidate=json.loads(raw)
                if candidate.get('departure_consent') and candidate.get('basket') == computed:
                    _review(db,uid,group_id,review_id,stamp,host=True)
                    return {'review_id':review_id,'status':'PREPARED','total_paise':computed['total_paise'],
                            'checkout_authorization':'NOT_GRANTED'}
        except (ValueError,TypeError,KeyError,groups.GroupConflict):
            raise groups.GroupConflict('The saved basket needs explicit repair before review.') from None
        return _create_review(db,uid,group_id,revision,previous,computed,stamp)


def _repair_limit(name,default,maximum):
    try:
        value=int(os.environ.get(name,str(default)))
        if not 1<=value<=maximum:raise ValueError()
        return value
    except (TypeError,ValueError):raise groups.GroupConflict('Repair search configuration is invalid.') from None


def repair(path,uid,group_id,revision,*,bearer_digest=None,now=None):
    """Create verified reviews from bounded, current catalog-driven alternatives.

    Searches dish identities and bounded cost-weight adjustments while preserving
    purchased quantities, participants, and participant-owned locks. Changes are
    proposed for approval, with consent carried only for equivalent obligations.
    """
    stamp=time.time() if now is None else now
    candidate_limit=_repair_limit('TWIGGY_GROUP_REPAIR_CANDIDATES',512,4096)
    allocation_limit=_repair_limit('TWIGGY_GROUP_REPAIR_ALLOCATION_CANDIDATES',128,4096)
    combination_limit=_repair_limit('TWIGGY_GROUP_REPAIR_COMBINATIONS',500,5000)
    alternative_limit=_repair_limit('TWIGGY_GROUP_REPAIR_ALTERNATIVES',3,5)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,revision,host=True)
        previous=_active(db,group_id)
        if not previous:raise groups.GroupConflict('No combined basket to repair.')
        pending=db.execute("SELECT count(*) FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]
        alternative_limit=min(alternative_limit,10-pending)
        if alternative_limit<1:raise groups.GroupConflict('Too many pending reviews.')
        try:
            saved=json.loads(previous[1]);old=saved['items'] if saved.get('schema')==SCHEMA else [{**saved,'selection_id':previous[0]}]
            items=_request_items(old)
            if not 1<=len(items)<=20:raise ValueError()
        except (TypeError,ValueError,KeyError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
        if candidate_limit<len(items):raise groups.GroupConflict('Repair candidate limit is below the number of selections.')
        locks=_locks(db,group_id);locked={entry['selection_id'] for entry in locks}
        catalog=commerce.catalog(db);counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        from backend.group_mixed_basket import _consent_catalog
        listings=_consent_catalog(catalog)
        consent=repair_consent_source(db,uid,group_id,revision,previous,stamp)
        candidates=sorted(dish for dish,count in counts.items() if count==1)
        options=[];checks=0;incomplete=any(count!=1 for count in counts.values());unknown=False
        per_selection=max(1,candidate_limit//len(items))
        allocation_per_selection=allocation_limit//len(items)
        for item in items:
            ordered=[item['dish_id']] if item['selection_id'] in locked else [item['dish_id']]+[dish for dish in candidates if dish!=item['dish_id']]
            valid=[]; allocation_tested=0
            # Preserve the existing dish candidate budget. The additional weight
            # search has its own independent admission limit, and its output
            # never applies without the same unanimous review as a changed dish.
            fixed_limit=per_selection
            def proposals():
                nonlocal incomplete
                if len(ordered)>fixed_limit:incomplete=True
                for dish in ordered[:fixed_limit]:
                    yield dish,item['shares'],False
                if item['selection_id'] in locked:return
                # This is a bounded neighborhood, not an exhaustive allocation
                # solver; failures must therefore remain indeterminate.
                incomplete=True
                for delta in range(1,10000):
                    for index,share in enumerate(item['shares']):
                        for direction in (1,-1):
                            weight=share['weight']+direction*delta
                            if not 1<=weight<=10000:continue
                            adjusted=[dict(value) for value in item['shares']]
                            adjusted[index]['weight']=weight
                            for dish in ordered[:fixed_limit]:yield dish,adjusted,True
            for dish,shares,changed_allocation in proposals():
                if changed_allocation:
                    if allocation_tested>=allocation_per_selection:incomplete=True;break
                    allocation_tested+=1
                checks+=1
                try:quote=shared._quote_in_transaction(db,uid,group_id,revision,dish,item['quantity'],shares)
                except groups.GroupConflict:unknown=True;continue
                if quote.get('status')=='VERIFIED_QUOTE':valid.append({'dish_id':dish,'shares':shares,'changed_allocation':changed_allocation})
                elif quote.get('status') in ('UNKNOWN','STALE'):unknown=True
            if not valid:
                return {'status':'NEEDS_CUSTOMER_DECISION' if locked or unknown or incomplete else 'NO_VERIFIED_ALTERNATIVE',
                    'search_complete':not incomplete and not unknown,'candidate_checks':checks,'combinations_checked':0,
                    'message':'No verified basket was found. Check locks, participant requirements, individual selections and catalog facts.',
                    'checkout_authorization':'NOT_GRANTED'}
            options.append(valid)
        def priority(indices):
            return (sum(options[i][n]['changed_allocation'] for i,n in enumerate(indices)),
                    sum(options[i][n]['dish_id']!=items[i]['dish_id'] for i,n in enumerate(indices)),indices)
        start=(0,)*len(items);heap=[priority(start)];seen={start};tested=0;alternatives=[]
        while heap and tested<combination_limit:
            _,_,indices=heapq.heappop(heap);tested+=1
            proposed=[{**item,'dish_id':options[i][indices[i]]['dish_id'],'shares':options[i][indices[i]]['shares']} for i,item in enumerate(items)]
            try:computed=_compute(db,uid,group_id,revision,proposed)
            except groups.GroupConflict:computed=None
            if computed is not None:
                obligations=repair_obligations(db,group_id,computed,catalog=catalog,listings=listings)
                eligible=[]
                if consent:
                    source,checksum,expiry,saved,approvals,version=consent
                    comparable=obligations if version==2 else repair_obligations(
                        db,group_id,computed,catalog=catalog,listings=listings,version=version)
                    eligible=[entry for entry in approvals if entry[0] in comparable
                              and comparable[entry[0]]==saved.get(entry[0])]
                evidence={'source_review_id':source,'source_payload_sha256':checksum,
                          'members':sorted(entry[0] for entry in eligible)} if eligible else None
                review=_create_review(db,uid,group_id,revision,previous,computed,stamp,
                    departure=evidence,expires_at=expiry if eligible else None,obligations=obligations)
                if eligible:
                    store_equivalent_approvals(db,uid,group_id,revision,review['review_id'],eligible,stamp)
                alternatives.append({**review,'changed_selections':sum(proposed[i]['dish_id']!=items[i]['dish_id'] for i in range(len(items))),
                    'changed_allocations':sum(options[i][indices[i]]['changed_allocation'] for i in range(len(items)))})
                if len(alternatives)>=alternative_limit:break
            for i,index in enumerate(indices):
                if index+1<len(options[i]):
                    nxt=indices[:i]+(index+1,)+indices[i+1:]
                    if nxt not in seen:seen.add(nxt);heapq.heappush(heap,priority(nxt))
        complete=not heap and not incomplete and not unknown and len(alternatives)<alternative_limit
        if alternatives:
            return {**alternatives[0],'alternatives':alternatives,'search_complete':complete,
                'candidate_checks':checks,'combinations_checked':tested,
                'message':'Compare the eligible baskets and collect any remaining approvals.'}
        return {'status':'NO_VERIFIED_ALTERNATIVE' if complete and not locks else 'NEEDS_CUSTOMER_DECISION',
                'search_complete':complete,'candidate_checks':checks,'combinations_checked':tested,
                'message':'No verified basket was found within this search. Check locks, budgets and participant requirements.',
                'checkout_authorization':'NOT_GRANTED'}

def _review(db,uid,group_id,review_id,now,host=False):
    groups._id(group_id);groups._id(review_id)
    member=db.execute('SELECT role,member_id,selection_revision FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
    row=db.execute('SELECT host_user_id,group_revision,quote_id,quote_json,state,expires_at FROM group_shared_reviews_v1 WHERE group_id=? AND review_id=?',(group_id,review_id)).fetchone()
    if not member or not row or (host and member[0]!='HOST') or row[4]!='PREPARED' or now>=row[5]:raise groups.GroupConflict('Basket review unavailable.')
    try:
        payload=json.loads(row[3]);groups._group(db,row[0],group_id,row[1],host=True)
        if payload['schema']!=SCHEMA or digest(payload)!=row[2]:raise ValueError()
        prior=_active(db,group_id)
        expected={'selection_id':prior[0],'digest':sha256(prior[1].encode()).hexdigest()} if prior else None
        if payload['previous']!=expected:raise ValueError()
        calculated=_compute(db,row[0],group_id,row[1],_request_items(payload['basket']['items']),allow_empty=payload['basket'].get('individual_only') is True)
        if calculated!=payload['basket']:raise ValueError()
        if 'repair_obligations' in payload:
            version=payload.get('repair_obligation_version',1)
            if (type(version) is not int or version not in (1,2) or
                    repair_obligations(db,group_id,calculated,version=version)!=payload['repair_obligations']):
                raise ValueError()
        return member,row,payload
    except (TypeError,ValueError,KeyError,groups.GroupConflict):raise groups.GroupConflict('Basket review is stale.') from None

def inspect(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        member,row,payload=_review(db,uid,group_id,review_id,stamp)
        approved={r[0] for r in db.execute('SELECT member_id FROM group_shared_review_approvals_v1 WHERE review_id=?',(review_id,))}
        members={r[0] for r in db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=?',(group_id,))}
        items=[]
        for item in payload['basket']['items']:
            own=next((s for s in item['shares'] if s['member_id']==member[1]),None)
            relevant=[lock for lock in payload['basket'].get('locks',[]) if lock['selection_id']==item['selection_id']]
            items.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],
                'subtotal_paise':item['subtotal_paise'],'my_share':own,'total_weight':sum(share['weight'] for share in item['shares']),
                'my_lock':any(lock['member_id']==member[1] for lock in relevant),'lock_count':len(relevant)})
        previous=[]
        prior=_active(db,group_id)
        if prior:
            old=json.loads(prior[1]);old_items=old['items'] if old.get('schema')==SCHEMA else [{**old,'selection_id':prior[0]}]
            for item in old_items:
                own=next((s for s in item['shares'] if s['member_id']==member[1]),None)
                previous.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],
                    'subtotal_paise':item['subtotal_paise'],'my_share':own,'total_weight':sum(share['weight'] for share in item['shares'])})
        return {'status':'PREPARED','review_id':review_id,'items':items,'personal_items':payload['basket']['personal_items'],
                'total_paise':payload['basket']['total_paise'],
                'previous_items':previous,'approval_required':member[1] not in approved,'all_approved':members==approved,'checkout_authorization':'NOT_GRANTED'}

def approve(path,uid,group_id,review_id,*,allow_equivalent=False,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        member,_,_=_review(db,uid,group_id,review_id,stamp)
        db.execute('INSERT OR IGNORE INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',(review_id,member[1],uid,member[2],stamp))
        db.execute('DELETE FROM group_shared_consent_scope_v1 WHERE review_id=? AND member_id=?',(review_id,member[1]))
        if allow_equivalent:
            group=groups._group(db,uid,group_id)
            db.execute('INSERT INTO group_shared_consent_scope_v1 VALUES(?,?,?,?)',
                       (review_id,member[1],group[2],groups.multiple_restaurants(db,group_id)))
        return {'status':'APPROVED','checkout_authorization':'NOT_GRANTED'}

def apply(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        group=groups._group(db,uid,group_id,host=True)
        current=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
        if current and current[1]==review_id:
            try:
                quote=json.loads(current[3])
                if group[1]!=current[2] or quote.get('schema')!=SCHEMA:raise ValueError()
                capture(db,uid,group_id,current[2],current,quote,stamp)
            except (ValueError,KeyError,TypeError,groups.GroupConflict):raise groups.GroupConflict('Applied basket needs reconciliation.') from None
            return {'status':'APPLIED','basket_id':current[0],'group_revision':current[2],'replayed':True,'checkout_authorization':'NOT_GRANTED'}
        _,row,payload=_review(db,uid,group_id,review_id,stamp,host=True)
        members=db.execute('SELECT member_id,user_id,selection_revision FROM collaborative_members_v1 WHERE group_id=?',(group_id,)).fetchall()
        approved=db.execute('SELECT member_id,user_id,selection_revision FROM group_shared_review_approvals_v1 WHERE review_id=?',(review_id,)).fetchall()
        if set(members)!=set(approved):raise groups.GroupConflict('Every participant must approve the basket.')
        prior=_active(db,group_id)
        if prior:db.execute('UPDATE group_fractional_selections_v1 SET active=0 WHERE selection_id=? AND group_id=? AND active=1',(prior[0],group_id))
        if db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[1])).rowcount!=1:raise groups.GroupConflict('Group changed.')
        newrev=row[1]+1;computed=_compute(db,uid,group_id,newrev,_request_items(payload['basket']['items']),allow_empty=payload['basket'].get('individual_only') is True)
        for key in ('items','personal_items','personal_subtotal_paise','total_paise','locks','individual_only'):
            if computed.get(key)!=payload['basket'].get(key):raise groups.GroupConflict('Basket changed. Review again.')
        basket_id=secrets.token_urlsafe(24)
        db.execute('INSERT INTO group_fractional_selections_v1(selection_id,group_id,review_id,group_revision,quote_json,created_at) VALUES(?,?,?,?,?,?)',(basket_id,group_id,review_id,newrev,canonical(computed),stamp))
        # Other reviews of the previous revision are stale after this apply.
        # Retire only combined-basket reviews; the selected review remains
        # available as historical evidence for checkout and receipts.
        siblings=db.execute("SELECT review_id,quote_json FROM group_shared_reviews_v1 WHERE group_id=? AND group_revision=? AND review_id<>? AND state='PREPARED'",(group_id,row[1],review_id)).fetchall()
        for sibling,raw in siblings:
            try:is_basket=json.loads(raw).get('schema')==SCHEMA
            except (ValueError,TypeError):is_basket=False
            if is_basket:db.execute("UPDATE group_shared_reviews_v1 SET state='WITHDRAWN' WHERE review_id=? AND state='PREPARED'",(sibling,))
        return {'status':'APPLIED','basket_id':basket_id,'group_revision':newrev,'replayed':False,'checkout_authorization':'NOT_GRANTED'}

def capture(db,uid,group_id,revision,row,quote,now):
    from backend import allocation_verifier,group_decision_receipts,group_fractional_checkout as checkout
    from backend import group_mixed_basket
    if not group_mixed_basket.verify_committed(db,group_id,row[0],row[1],quote):
        raise groups.GroupConflict('Mixed basket consent evidence is unavailable.')
    review=db.execute('SELECT quote_id,quote_json,state,expires_at FROM group_shared_reviews_v1 WHERE review_id=? AND group_id=?',(row[1],group_id)).fetchone()
    if not review or review[2]!='PREPARED' or now>=review[3]:raise groups.GroupConflict('Basket approval expired.')
    try:
        payload=json.loads(review[1])
        if payload['schema']!=SCHEMA or digest(payload)!=review[0]:raise ValueError()
        if any(payload['basket'].get(k)!=quote.get(k) for k in ('items','personal_items','personal_subtotal_paise','total_paise','locks','individual_only')):raise ValueError()
        if _compute(db,uid,group_id,revision,_request_items(quote['items']),allow_empty=quote.get('individual_only') is True)!=quote:raise ValueError()
        prior=payload['previous']
        if prior:
            old=db.execute('SELECT quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=? AND active=0',(group_id,prior['selection_id'])).fetchone()
            if not old or sha256(old[0].encode()).hexdigest()!=prior['digest']:raise ValueError()
    except (ValueError,KeyError,TypeError,groups.GroupConflict):raise groups.GroupConflict('Basket changed. Review again.') from None
    members=[];selected={i['dish_id'] for i in quote['items']};group=groups._group(db,uid,group_id,revision,host=True)
    for user_id,member_id,budget in db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
        personal=[{'dish_id':d,'quantity':q,'locked':bool(l)} for d,q,l in db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,user_id)).fetchall()]
        selected.update(i['dish_id'] for i in personal);user=commerce.profile(db,user_id);conf=commerce.settings(db,user_id);own=groups._requirements(db,user_id,group_id)
        required_quantity=None
        if own['revision']:
            state,_=groups._validated_requirements(own['values'],own['revision']);effective=request_intelligence.compose(user,conf,state)
            required_quantity=effective['quantity']
            has_share=any(s['member_id']==member_id for item in quote['items'] for s in item['shares'])
            if effective['status']!='READY' or not shared.verified_quantity(
                    required_quantity,sum(item['quantity'] for item in personal),has_share):
                raise groups.GroupConflict('Participant requirements need review.')
            levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
            if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
            conf['request_allergens']=effective['allergens']
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):conf[field]=effective[field]
        if budget is not None:conf['budget_paise']=min(budget,conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100)
        safe={k:user.get(k) for k in ('diet','allergens','budget','city')}
        safe.update({k:user.get(k) if conf.get('max_eta_minutes') is not None else None for k in ('latitude','longitude')})
        members.append({'member_id':member_id,'user_id':user_id,'policy':safe,'constraints':conf,'items':personal,
                        **({'required_quantity':required_quantity} if required_quantity is not None else {})})
    full=commerce.catalog(db);counts=Counter(d['id'] for r in full for d in r['dishes'])
    if any(counts[d]!=1 for d in selected):raise groups.GroupConflict('Catalog facts unavailable.')
    catalog=[]
    for restaurant in full:
        dishes=[{k:d[k] for k in (*group_decision_receipts._DISH,'name') if k in d} for d in restaurant['dishes'] if d['id'] in selected]
        if dishes:catalog.append({**{k:restaurant[k] for k in (*group_decision_receipts._RESTAURANT,'name','cuisine') if k in restaurant},'dishes':dishes})
    approvals=[{'member_id':m,'user_id':u,'selection_revision':r} for m,u,r in db.execute('SELECT member_id,user_id,selection_revision FROM group_shared_review_approvals_v1 WHERE review_id=? ORDER BY member_id',(row[1],))]
    evidence={'version':2,'group_id':group_id,'selection_id':row[0],'group_revision':revision,'bindings':quote['bindings'],
        'shared_budget_paise':group[2],'allow_multiple_restaurants':groups.multiple_restaurants(db,group_id),
        'participants':members,'catalog':catalog,'selections':quote['items'],'approvals':approvals}
    if quote.get('individual_only') is True:evidence['individual_only']=True
    if quote.get('locks'):evidence['locks']=quote['locks']
    evidence['snapshot']=snapshot(catalog,members,quote['items'])
    if evidence['snapshot']['total_paise']!=quote['total_paise'] or not verify(evidence):raise groups.GroupConflict('Combined basket could not be verified.')
    return evidence

def snapshot(catalog,participants,selections):
    from backend import group_fractional_checkout as checkout
    # The existing snapshot derives authoritative dish facts and restaurant
    # partitions; represent all shared quantities as synthetic personal items.
    if not selections:return checkout._snapshot(catalog,participants,None)
    synthetic={'items':[{'dish_id':i['dish_id'],'quantity':i['quantity']} for i in selections[1:]]}
    return checkout._snapshot(catalog,[*participants,synthetic],selections[0])

def verify(e):
    from backend import allocation_verifier
    try:
        if e['version']!=2 or type(e['allow_multiple_restaurants']) is not bool:return False
        people=e['participants'];selections=e['selections'];catalog=e['catalog']
        if not 1<=len(people)<=20 or len(selections)>20 or (not selections and e.get('individual_only') is not True):return False
        if len({m['member_id'] for m in people})!=len(people) or len({m['user_id'] for m in people})!=len(people):return False
        locks=e.get('locks',[])
        if (not isinstance(locks,list) or len({(x['selection_id'],x['member_id']) for x in locks})!=len(locks)
            or not _locks_match(locks,selections,[(m['user_id'],m['member_id'],None) for m in people])):return False
        index={d['id']:(r,d) for r in catalog for d in r['dishes']};counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        member_ids={m['member_id'] for m in people};identities=set();costs=Counter();physical=0
        for selection in selections:
            sid=groups._id(selection['selection_id']);dish=selection['dish_id'];qty=selection['quantity']
            if sid in identities or counts[dish]!=1 or type(qty) is not int or not 1<=qty<=20:return False
            identities.add(sid);physical+=qty;price=index[dish][1].get('price_paise')
            if type(price) is not int or price<0 or selection['unit_price_paise']!=price or selection['subtotal_paise']!=price*qty:return False
            shares=selection['shares']
            if shared.allocate_cost(price*qty,[{'member_id':s['member_id'],'weight':s['weight']} for s in shares])!=shares:return False
            if not {s['member_id'] for s in shares}<=member_ids:return False
            for share in shares:costs[share['member_id']]+=share['cost_paise']
        approvals=e['approvals'];required={(m['member_id'],m['user_id']) for m in people};revisions={b['member_id']:b['selection_revision'] for b in e['bindings']['members']}
        if not isinstance(approvals,list) or len(approvals)!=len(required) or {(a['member_id'],a['user_id']) for a in approvals}!=required:return False
        if set(revisions)!=member_ids or any(revisions.get(a['member_id'])!=a['selection_revision'] for a in approvals):return False
        restaurants=set()
        for member in people:
            personal=member['items'];names=[i['dish_id'] for i in personal]
            if len(set(names))!=len(names) or any(counts[n]!=1 for n in names):return False
            if any(type(i['quantity']) is not int or not 1<=i['quantity']<=20 or type(i['locked']) is not bool for i in personal):return False
            physical+=sum(i['quantity'] for i in personal);slots=[{'quantity':i['quantity'],'requirements':{}} for i in personal];assigned=list(names)
            personal_cost=sum(index[i['dish_id']][1]['price_paise']*i['quantity'] for i in personal)
            for selection in selections:
                if any(s['member_id']==member['member_id'] for s in selection['shares']):slots.append({'quantity':selection['quantity'],'requirements':{}});assigned.append(selection['dish_id'])
            restaurants.update(index[d][0]['id'] for d in assigned)
            conf=member['constraints'];user=member['policy'];budget=conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100
            if not shared.verified_quantity(member.get('required_quantity'),sum(i['quantity'] for i in personal),
                                            member['member_id'] in costs):return False
            if type(budget) is not int or personal_cost+costs[member['member_id']]>budget:return False
            if slots and allocation_verifier.verify(user,{**conf,'budget_paise':10**15},catalog,slots,assigned,allow_multiple_restaurants=e['allow_multiple_restaurants'])['status']!='VERIFIED':return False
        if physical>20 or (len(restaurants)>1 and not e['allow_multiple_restaurants']):return False
        actual=snapshot(catalog,people,selections)
        if actual!=e['snapshot'] or sum(costs.values())+sum(index[i['dish_id']][1]['price_paise']*i['quantity'] for m in people for i in m['items'])!=actual['total_paise']:return False
        return e['shared_budget_paise'] is None or actual['total_paise']<=e['shared_budget_paise']
    except (KeyError,TypeError,ValueError,OverflowError,groups.GroupConflict):return False

def list_reviews(path,uid,group_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);groups._group(db,uid,group_id)
        rows=db.execute("SELECT review_id,quote_json FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>? ORDER BY created_at DESC LIMIT 10",(group_id,stamp)).fetchall()
        result=[]
        for ident,raw in rows:
            try:
                if json.loads(raw).get('schema')==SCHEMA:result.append(ident)
            except (ValueError,TypeError):continue
        return {'review_ids':result}

def inspect_active(path,uid,group_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);group=groups._group(db,uid,group_id)
        member=db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
        row=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
        if not row:return {'status':'NONE'}
        try:
            quote=json.loads(row[3])
            if quote.get('schema')!=SCHEMA:return {'status':'LEGACY'}
            valid=group[1]==row[2]
            if valid:
                try:capture(db,group[0],group_id,row[2],row,quote,stamp)
                except groups.GroupConflict:valid=False
        except (ValueError,KeyError,TypeError):return {'status':'STALE','basket_id':row[0]}
        locks=_locks(db,group_id);items=[]
        for item in quote['items']:
            own=next((s for s in item['shares'] if s['member_id']==member[0]),None)
            relevant=[lock for lock in locks if lock['selection_id']==item['selection_id']]
            items.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],'subtotal_paise':item['subtotal_paise'],'my_share':own,
                          'my_lock':any(lock['member_id']==member[0] for lock in relevant),'lock_count':len(relevant)})
        return {'status':'ACTIVE' if valid else 'STALE','basket_id':row[0],'group_revision':row[2],'items':items,'total_paise':quote['total_paise'],
                'individual_only':quote.get('individual_only') is True,
                'facts':'CURRENTLY_VERIFIED' if valid else 'HISTORICAL_REVIEW_REQUIRED'}


def set_lock(path,uid,group_id,revision,selection_id,locked,*,bearer_digest=None,now=None):
    """A participant locks or unlocks only their own exact selection and share."""
    groups._id(selection_id)
    if type(locked) is not bool:raise groups.GroupConflict('Invalid lock request.')
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        group=groups._group(db,uid,group_id,revision)
        member=db.execute('SELECT member_id FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
        if not member:raise groups.GroupConflict('Participant unavailable.')
        existing=db.execute('SELECT 1 FROM group_shared_selection_locks_v1 WHERE group_id=? AND selection_id=? AND member_id=? AND user_id=?',(group_id,selection_id,member[0],uid)).fetchone()
        if bool(existing)==locked:return {'status':'UNCHANGED','group_revision':revision,'locked':locked}
        if locked:
            row=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
            if not row or row[2]!=revision:raise groups.GroupConflict('Basket needs a current review before locking.')
            try:
                quote=json.loads(row[3])
                if quote.get('schema')!=SCHEMA:raise ValueError()
                capture(db,group[0],group_id,revision,row,quote,stamp)
                item=next(i for i in quote['items'] if i['selection_id']==selection_id)
                share=next(s for s in item['shares'] if s['member_id']==member[0])
            except (ValueError,KeyError,TypeError,StopIteration,groups.GroupConflict):raise groups.GroupConflict('Your current shared selection could not be verified.') from None
            db.execute('INSERT INTO group_shared_selection_locks_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                (group_id,selection_id,member[0],uid,item['dish_id'],item['quantity'],share['weight'],share['cost_paise'],stamp))
        else:
            db.execute('DELETE FROM group_shared_selection_locks_v1 WHERE group_id=? AND selection_id=? AND member_id=? AND user_id=?',(group_id,selection_id,member[0],uid))
        if db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,revision)).rowcount!=1:
            raise groups.GroupConflict('Group changed.')
        return {'status':'LOCKED' if locked else 'UNLOCKED','group_revision':revision+1,'locked':locked,'checkout_authorization':'NOT_GRANTED'}
