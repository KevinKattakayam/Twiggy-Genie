"""Basket-scoped multi-dish planning with exact participant attribution.

Review contains the complete proposed shared basket and all affected members
approve that revision. A review is never checkout authority.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time
from backend import collaborative_groups as groups, commerce, group_shared_dishes as shared, request_intelligence
from backend.dev_api import connect

SCHEMA='SHARED_BASKET_V22'

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(value):return sha256(canonical(value).encode()).hexdigest()

def _compute(db,uid,group_id,revision,items):
    group=groups._group(db,uid,group_id,revision,host=True)
    if not isinstance(items,list) or not 1<=len(items)<=20:raise groups.GroupConflict('Choose one to twenty shared selections.')
    normalized=[];ids=set();members=db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
    totals=Counter();restaurants=set();bindings=None;personal_total=0;personal_counts=Counter()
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
        for cost in quote['shares']:totals[cost['member_id']]+=cost['cost_paise']
    catalog=commerce.catalog(db);counts=Counter(d['id'] for r in catalog for d in r['dishes']);index={d['id']:(r,d) for r in catalog for d in r['dishes']}
    total=personal_total+sum(i['subtotal_paise'] for i in normalized)
    physical=sum(i['quantity'] for i in normalized)
    for user_id,member_id,member_budget in members:
        selected=db.execute('SELECT dish_id,quantity FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,user_id)).fetchall()
        if any(counts[did]!=1 for did,_ in selected):raise groups.GroupConflict('Catalog facts unavailable.')
        physical+=sum(q for _,q in selected);own_cost=sum(index[d][1]['price_paise']*q for d,q in selected)
        personal_counts.update(dict(selected))
        restaurants.update(index[d][0]['id'] for d,_ in selected)
        user=commerce.profile(db,user_id);conf=commerce.settings(db,user_id);own=groups._requirements(db,user_id,group_id)
        if own['revision']:
            state,_=groups._validated_requirements(own['values'],own['revision']);effective=request_intelligence.compose(user,conf,state)
            if effective['status']!='READY' or effective['quantity'] is not None:raise groups.GroupConflict('Participant requirements need review.')
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):conf[field]=effective[field]
        budget=conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100
        if member_budget is not None:budget=min(budget,member_budget)
        if own_cost+totals[member_id]>budget:raise groups.GroupConflict('A participant budget would be exceeded.')
    for item in normalized:
        if counts[item['dish_id']]!=1:raise groups.GroupConflict('Catalog facts unavailable.')
        restaurants.add(index[item['dish_id']][0]['id'])
    if physical>20:raise groups.GroupConflict('The basket exceeds the twenty purchased-unit limit.')
    if len(restaurants)>1 and not groups.multiple_restaurants(db,group_id):raise groups.GroupConflict('Multiple restaurants are not enabled.')
    if group[2] is not None and total>group[2]:raise groups.GroupConflict('The shared budget would be exceeded.')
    personal_items=[{'dish_id':dish,'quantity':qty,'subtotal_paise':index[dish][1]['price_paise']*qty}
                    for dish,qty in sorted(personal_counts.items())]
    if sum(item['subtotal_paise'] for item in personal_items)!=personal_total:raise groups.GroupConflict('Personal items changed.')
    return {'schema':SCHEMA,'items':sorted(normalized,key=lambda x:x['selection_id']),'bindings':bindings,
            'personal_items':personal_items,'personal_subtotal_paise':personal_total,'total_paise':total}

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
        payload={'schema':SCHEMA,'basket':computed,'previous':{'selection_id':previous[0],'digest':sha256(previous[1].encode()).hexdigest()} if previous else None}
        if db.execute("SELECT count(*) FROM group_shared_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:raise groups.GroupConflict('Too many pending reviews.')
        review=secrets.token_urlsafe(24);fingerprint=digest(payload)
        db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',(review,group_id,uid,revision,fingerprint,canonical(payload),'PREPARED',stamp+shared.SHARED_REVIEW_TTL,stamp))
        return {'review_id':review,'status':'PREPARED','total_paise':computed['total_paise'],'checkout_authorization':'NOT_GRANTED'}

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
        calculated=_compute(db,row[0],group_id,row[1],_request_items(payload['basket']['items']))
        if calculated!=payload['basket']:raise ValueError()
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
            items.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],
                'subtotal_paise':item['subtotal_paise'],'my_share':own})
        previous=[]
        prior=_active(db,group_id)
        if prior:
            old=json.loads(prior[1]);old_items=old['items'] if old.get('schema')==SCHEMA else [{**old,'selection_id':prior[0]}]
            for item in old_items:
                own=next((s for s in item['shares'] if s['member_id']==member[1]),None)
                previous.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],
                    'subtotal_paise':item['subtotal_paise'],'my_share':own})
        return {'status':'PREPARED','review_id':review_id,'items':items,'personal_items':payload['basket']['personal_items'],
                'total_paise':payload['basket']['total_paise'],
                'previous_items':previous,'approval_required':member[1] not in approved,'all_approved':members==approved,'checkout_authorization':'NOT_GRANTED'}

def approve(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        member,_,_=_review(db,uid,group_id,review_id,stamp)
        db.execute('INSERT OR IGNORE INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',(review_id,member[1],uid,member[2],stamp))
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
        newrev=row[1]+1;computed=_compute(db,uid,group_id,newrev,_request_items(payload['basket']['items']))
        for key in ('items','personal_items','personal_subtotal_paise','total_paise'):
            if computed[key]!=payload['basket'][key]:raise groups.GroupConflict('Basket changed. Review again.')
        basket_id=secrets.token_urlsafe(24)
        db.execute('INSERT INTO group_fractional_selections_v1(selection_id,group_id,review_id,group_revision,quote_json,created_at) VALUES(?,?,?,?,?,?)',(basket_id,group_id,review_id,newrev,canonical(computed),stamp))
        return {'status':'APPLIED','basket_id':basket_id,'group_revision':newrev,'replayed':False,'checkout_authorization':'NOT_GRANTED'}

def capture(db,uid,group_id,revision,row,quote,now):
    from backend import allocation_verifier,group_decision_receipts,group_fractional_checkout as checkout
    review=db.execute('SELECT quote_id,quote_json,state,expires_at FROM group_shared_reviews_v1 WHERE review_id=? AND group_id=?',(row[1],group_id)).fetchone()
    if not review or review[2]!='PREPARED' or now>=review[3]:raise groups.GroupConflict('Basket approval expired.')
    try:
        payload=json.loads(review[1])
        if payload['schema']!=SCHEMA or digest(payload)!=review[0]:raise ValueError()
        if any(payload['basket'][k]!=quote[k] for k in ('items','personal_items','personal_subtotal_paise','total_paise')):raise ValueError()
        if _compute(db,uid,group_id,revision,_request_items(quote['items']))!=quote:raise ValueError()
        prior=payload['previous']
        if prior:
            old=db.execute('SELECT quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=? AND active=0',(group_id,prior['selection_id'])).fetchone()
            if not old or sha256(old[0].encode()).hexdigest()!=prior['digest']:raise ValueError()
    except (ValueError,KeyError,TypeError,groups.GroupConflict):raise groups.GroupConflict('Basket changed. Review again.') from None
    members=[];selected={i['dish_id'] for i in quote['items']};group=groups._group(db,uid,group_id,revision,host=True)
    for user_id,member_id,budget in db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
        personal=[{'dish_id':d,'quantity':q,'locked':bool(l)} for d,q,l in db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,user_id)).fetchall()]
        selected.update(i['dish_id'] for i in personal);user=commerce.profile(db,user_id);conf=commerce.settings(db,user_id);own=groups._requirements(db,user_id,group_id)
        if own['revision']:
            state,_=groups._validated_requirements(own['values'],own['revision']);effective=request_intelligence.compose(user,conf,state)
            if effective['status']!='READY' or effective['quantity'] is not None:raise groups.GroupConflict('Participant requirements need review.')
            levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
            if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
            conf['request_allergens']=effective['allergens']
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):conf[field]=effective[field]
        if budget is not None:conf['budget_paise']=min(budget,conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100)
        safe={k:user.get(k) for k in ('diet','allergens','budget','city')}
        safe.update({k:user.get(k) if conf.get('max_eta_minutes') is not None else None for k in ('latitude','longitude')})
        members.append({'member_id':member_id,'user_id':user_id,'policy':safe,'constraints':conf,'items':personal})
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
    evidence['snapshot']=snapshot(catalog,members,quote['items'])
    if evidence['snapshot']['total_paise']!=quote['total_paise'] or not verify(evidence):raise groups.GroupConflict('Combined basket could not be verified.')
    return evidence

def snapshot(catalog,participants,selections):
    from backend import group_fractional_checkout as checkout
    # The existing snapshot derives authoritative dish facts and restaurant
    # partitions; represent all shared quantities as synthetic personal items.
    synthetic={'items':[{'dish_id':i['dish_id'],'quantity':i['quantity']} for i in selections[1:]]}
    return checkout._snapshot(catalog,[*participants,synthetic],selections[0])

def verify(e):
    from backend import allocation_verifier
    try:
        if e['version']!=2 or type(e['allow_multiple_restaurants']) is not bool:return False
        people=e['participants'];selections=e['selections'];catalog=e['catalog']
        if not 1<=len(people)<=20 or not 1<=len(selections)<=20:return False
        if len({m['member_id'] for m in people})!=len(people) or len({m['user_id'] for m in people})!=len(people):return False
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
        items=[]
        for item in quote['items']:
            own=next((s for s in item['shares'] if s['member_id']==member[0]),None)
            items.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],'subtotal_paise':item['subtotal_paise'],'my_share':own})
        return {'status':'ACTIVE' if valid else 'STALE','basket_id':row[0],'group_revision':row[2],'items':items,'total_paise':quote['total_paise'],
                'facts':'CURRENTLY_VERIFIED' if valid else 'HISTORICAL_REVIEW_REQUIRED'}
