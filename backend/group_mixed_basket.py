"""One reviewed, atomic personal-and-shared basket change; never checkout authority.

The host supplies complete desired personal and shared selections. All current
members approve the exact bound proposal. Candidate validation uses a rollback
savepoint and the existing shared quote and independent checkout verifier. No
candidate mutation can escape that savepoint.
"""
from contextlib import closing
from collections import Counter
from hashlib import sha256
import heapq
import itertools
import json
import secrets
import time

from backend import collaborative_groups as groups, commerce, group_allocation_verifier, group_proposals
from backend import group_shared_basket as basket, group_shared_dishes as shared
from backend.dev_api import connect
from backend.search import normalized

SCHEMA = 'MIXED_BASKET_V33'
TTL = shared.SHARED_REVIEW_TTL


def _repair_candidate_order(original, candidate):
    """Rank comparable listings by available continuity facts, not their IDs.

    This is a bounded discovery heuristic, not a feasibility check or an
    optimality claim. Missing metadata is never treated as a match.
    """
    venue,dish=candidate
    def text(value):return normalized(value.strip()) if isinstance(value,str) and value.strip() else ''
    if original:
        old_venue,old_dish=original
        old_id=old_venue.get('id');venue_id=venue.get('id')
        same_venue=0 if isinstance(old_id,str) and old_id and old_id==venue_id else 1
        old_cuisine=text(old_venue.get('cuisine')); cuisine=text(venue.get('cuisine'))
        same_cuisine=0 if old_cuisine and old_cuisine==cuisine else 1
        old_kind=old_dish.get('kind');kind=dish.get('kind')
        same_kind=0 if old_kind in ('veg','egg','meat') and old_kind==kind else 1
        old_price=old_dish.get('price_paise');price=dish.get('price_paise')
        price_rank=((0,abs(price-old_price)) if type(price) is int and price>=0 and type(old_price) is int and old_price>=0
                    else (1,price) if type(price) is int and price>=0 else (2,0))
    else:
        same_venue=same_cuisine=same_kind=0;price=dish.get('price_paise')
        price_rank=(0,price) if type(price) is int and price>=0 else (1,0)
    return (same_venue,same_cuisine,same_kind,price_rank,text(venue.get('name')),text(dish.get('name')),dish['id'])


def _departure_candidates(base, affected):
    """Yield a bounded-search neighborhood, never an exhaustive allocation.

    Besides individual changes, try the same owner's weight across multiple
    affected selections and pairs of independent changes. Geometric steps can
    reach materially different allocations without iterating 10,000 weights.
    The caller limits complete-basket verification and discloses truncation.
    """
    yield base
    positions=[(index,offset,share['member_id'],share['weight'])
               for index in affected for offset,share in enumerate(base[index]['shares'])]
    def adjusted(changes):
        variant=[{**item,'shares':[dict(s) for s in item['shares']]} for item in base]
        for index,offset,weight in changes:
            if not 1<=weight<=10000:return None
            variant[index]['shares'][offset]['weight']=weight
        return variant
    for delta in (1,2,4,8,16,32,64,128,256,512,1024,2048,4096,8192):
        operations=[(index,offset,owner,weight+direction*delta)
                    for index,offset,owner,weight in positions for direction in (1,-1)
                    if 1<=weight+direction*delta<=10000]
        for index,offset,_,weight in operations:
            yield adjusted([(index,offset,weight)])
        for owner in sorted({owner for _,_,owner,_ in positions}):
            owned=[(index,offset,weight) for index,offset,member,weight in positions if member==owner]
            if len(owned)<2:continue
            for direction in (1,-1):
                candidate=adjusted([(index,offset,weight+direction*delta) for index,offset,weight in owned])
                if candidate is not None:yield candidate
        for left,right in itertools.combinations(operations,2):
            if left[0]==right[0]:continue
            yield adjusted([(left[0],left[1],left[3]),(right[0],right[1],right[3])])


def _members(db, group_id):
    return db.execute('SELECT user_id,member_id,selection_revision FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()


def _personal(db,group_id,members):
    return [{'member_id':member_id,'user_id':uid,'selection_revision':revision,
             'items':[{'dish_id':dish,'quantity':qty,'locked':bool(locked)} for dish,qty,locked in db.execute(
                 'SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,uid)).fetchall()]}
            for uid,member_id,revision in members]


def _desired(before, personal):
    if not isinstance(personal,list) or len(personal)!=len(before):raise groups.GroupConflict('Specify each participant selection.')
    indexed={entry['member_id']:entry for entry in before}
    if any(not isinstance(entry,dict) or set(entry)!={'member_id','items'} or not isinstance(entry.get('member_id'),str) for entry in personal):raise groups.GroupConflict('Invalid personal selections.')
    if len({entry['member_id'] for entry in personal})!=len(before):raise groups.GroupConflict('Invalid participant selections.')
    desired=[]; count=0
    for entry in personal:
        old=indexed.get(entry['member_id'])
        if old is None or not isinstance(entry['items'],list) or len(entry['items'])>20:raise groups.GroupConflict('Invalid participant selections.')
        items=[]; ids=set()
        for choice in entry['items']:
            if (not isinstance(choice,dict) or set(choice)!={'dish_id','quantity'} or not isinstance(choice['dish_id'],str)
                or not 1<=len(choice['dish_id'])<=120 or type(choice['quantity']) is not int or not 1<=choice['quantity']<=20
                or choice['dish_id'] in ids):raise groups.GroupConflict('Invalid personal selection.')
            ids.add(choice['dish_id']);count+=choice['quantity']
            locked=next((x for x in old['items'] if x['dish_id']==choice['dish_id'] and x['locked']),None)
            if locked and locked['quantity']!=choice['quantity']:raise groups.GroupConflict('Protected selections cannot change.')
            items.append({'dish_id':choice['dish_id'],'quantity':choice['quantity'],'locked':bool(locked)})
        if any(x['locked'] and not any(y['dish_id']==x['dish_id'] and y['quantity']==x['quantity'] for y in items) for x in old['items']):
            raise groups.GroupConflict('Protected selections cannot change.')
        desired.append({**{k:old[k] for k in ('member_id','user_id','selection_revision')},'items':sorted(items,key=lambda x:x['dish_id'])})
    if count>20:raise groups.GroupConflict('Basket exceeds the purchased-unit limit.')
    return sorted(desired,key=lambda x:x['member_id'])


def _change_personal(db,group_id,before,after):
    for old,new in zip(before,after):
        if old['items']==new['items']:continue
        db.execute('DELETE FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,old['user_id']))
        db.executemany('INSERT INTO collaborative_selections_v1 VALUES(?,?,?,?,?)',[
            (group_id,old['user_id'],item['dish_id'],item['quantity'],int(item['locked'])) for item in new['items']])
        if db.execute('UPDATE collaborative_members_v1 SET selection_revision=selection_revision+1 WHERE group_id=? AND user_id=? AND selection_revision=?',
                      (group_id,old['user_id'],old['selection_revision'])).rowcount!=1:raise groups.GroupConflict('Participant changed.')


def _shared_items(previous, requested,*,allow_empty=False):
    if not previous:raise groups.GroupConflict('An active shared basket is required.')
    try:
        saved=json.loads(previous[1]); old=saved['items'] if saved.get('schema')==basket.SCHEMA else [{**saved,'selection_id':previous[0]}]
        old_ids={item['selection_id'] for item in old}
    except (KeyError,TypeError,ValueError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
    if not isinstance(requested,list) or len(requested)>20 or (not requested and not allow_empty):raise groups.GroupConflict('Invalid shared selections.')
    result=[]
    for item in requested:
        if not isinstance(item,dict) or not isinstance(item.get('selection_id'),str) or item['selection_id'] not in old_ids:
            raise groups.GroupConflict('Only existing shared selections can be repaired.')
        if set(item)=={'selection_id','dish_id'}:
            original=next(x for x in old if x['selection_id']==item['selection_id'])
            result.append({'selection_id':item['selection_id'],'dish_id':item['dish_id'],
                           'quantity':original['quantity'],'shares':[{'member_id':s['member_id'],'weight':s['weight']} for s in original['shares']]})
        elif set(item)=={'selection_id','dish_id','quantity','shares'}:
            result.append(item)
        else:raise groups.GroupConflict('Invalid shared selection.')
    return result


def _candidate(db,host,group_id,revision,before,after,items,previous):
    db.execute('SAVEPOINT mixed_candidate')
    try:
        _change_personal(db,group_id,before,after)
        result=basket._compute(db,host,group_id,revision,items,allow_empty=not items)
        # Run the separate checkout verifier against the complete hypothetical
        # candidate inside this savepoint. These placeholder approvals exist
        # only for validation and are rolled back with the candidate state.
        stamp=time.time();rid=secrets.token_urlsafe(24);bid=secrets.token_urlsafe(24)
        standard={'schema':basket.SCHEMA,'basket':result,'previous':{'selection_id':previous[0],
                   'digest':sha256(previous[1].encode()).hexdigest()}}
        db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                   (rid,group_id,host,revision,basket.digest(standard),basket.canonical(standard),'PREPARED',stamp+TTL,stamp))
        for uid,member_id,selection_revision in _members(db,group_id):
            db.execute('INSERT INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',(rid,member_id,uid,selection_revision,stamp))
        db.execute('UPDATE group_fractional_selections_v1 SET active=0 WHERE selection_id=? AND group_id=? AND active=1',(previous[0],group_id))
        db.execute('INSERT INTO group_fractional_selections_v1(selection_id,group_id,review_id,group_revision,quote_json,created_at) VALUES(?,?,?,?,?,?)',
                   (bid,group_id,rid,revision,basket.canonical(result),stamp))
        row=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE selection_id=?',(bid,)).fetchone()
        basket.capture(db,host,group_id,revision,row,result,stamp)
        return result
    finally:
        db.execute('ROLLBACK TO mixed_candidate');db.execute('RELEASE mixed_candidate')


def _payload(db,host,group_id,revision,personal,items,*,departure_member_id=None,host_removal=False):
    groups._group(db,host,group_id,revision,host=True)
    members=_members(db,group_id);before=_personal(db,group_id,members);after=_desired(before,personal)
    previous=basket._active(db,group_id)
    if not previous:raise groups.GroupConflict('An active basket is required.')
    try:
        saved=json.loads(previous[1])
        individual_only=saved.get('schema')==basket.SCHEMA and saved.get('individual_only') is True and saved.get('items')==[]
    except (ValueError,TypeError,AttributeError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
    items=_shared_items(previous,items,allow_empty=departure_member_id is not None or individual_only)
    candidate=_candidate(db,host,group_id,revision,before,after,items,previous)
    try: old=json.loads(previous[1]);old_items=old['items'] if old.get('schema')==basket.SCHEMA else [{**old,'selection_id':previous[0]}]
    except (ValueError,KeyError,TypeError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
    same_choices = before == after and basket._request_items(old_items) == basket._request_items(candidate['items'])
    if same_choices and old == candidate:
        raise groups.GroupConflict('No changes to review.')
    result={'schema':SCHEMA,'host_user_id':host,'group_id':group_id,'group_revision':revision,
            'bindings':group_allocation_verifier.current_bindings(db,host,group_id,revision),
            'account_fingerprint':group_proposals._fingerprint(db,group_id),
            'previous':{'selection_id':previous[0],'digest':sha256(previous[1].encode()).hexdigest()},
            'before_personal':before,'after_personal':after,'before_shared':old_items,'candidate':candidate}
    if departure_member_id is not None:
        target=next((person for person in after if person['member_id']==departure_member_id),None)
        role=db.execute('SELECT role FROM collaborative_members_v1 WHERE group_id=? AND member_id=?',(group_id,departure_member_id)).fetchone()
        remaining_ids={item['selection_id'] for item in candidate['items']}
        converted=[item for item in old_items if item['selection_id'] not in remaining_ids]
        expected={entry['member_id']:{item['dish_id']:dict(item) for item in entry['items']} for entry in before}
        conversions=[]
        for item in converted:
            owners=[s for s in item['shares'] if s['member_id']!=departure_member_id]
            if (len(owners)!=1 or not any(s['member_id']==departure_member_id for s in item['shares'])
                or owners[0]['member_id'] not in expected):
                raise groups.GroupConflict('A conversion requires exactly one remaining owner.')
            owner=owners[0]['member_id'];dish=item['dish_id'];quantity=item['quantity']
            prior=expected[owner].get(dish)
            if prior and prior['locked']:raise groups.GroupConflict('A protected personal selection cannot change.')
            expected[owner][dish]={'dish_id':dish,'quantity':quantity+(prior['quantity'] if prior else 0),'locked':False}
            conversions.append({'selection_id':item['selection_id'],'member_id':owner,'dish_id':dish,
                                'quantity':quantity,'previous_shares':item['shares']})
        unchanged_people=all(sorted(expected[new['member_id']].values(),key=lambda x:x['dish_id'])==new['items']
                             for new in after if new['member_id']!=departure_member_id)
        old_purchases={(item['selection_id'],item['dish_id'],item['quantity']) for item in old_items}
        new_purchases={(item['selection_id'],item['dish_id'],item['quantity']) for item in candidate['items']}
        converted_purchases={(item['selection_id'],item['dish_id'],item['quantity']) for item in converted}
        if (not target or not role or role[0]!='PARTICIPANT' or target['items'] or
            not unchanged_people or old_purchases!=new_purchases|converted_purchases or
            any(share['member_id']==departure_member_id for item in candidate['items'] for share in item['shares'])):
            raise groups.GroupConflict('Departure review must remove only the requesting participant’s selections and shares.')
        result['departure_member_id']=departure_member_id
        if host_removal:result['host_removal']=True
        if conversions:result['conversions']=conversions
    return result


def propose(path,uid,group_id,revision,personal,items,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        payload=_payload(db,uid,group_id,revision,personal,items)
        return _store_review(db,uid,group_id,revision,payload,stamp)


def _store_review(db,uid,group_id,revision,payload,stamp):
    checksum=basket.digest(payload);encoded=basket.canonical(payload)
    # An identical, still-current review represents the very same complete
    # consent scope. Reuse its identity rather than copying approvals: a
    # participant can still revoke their one original approval normally.
    previous=db.execute("SELECT review_id FROM group_mixed_reviews_v1 WHERE group_id=? AND host_user_id=? AND group_revision=? AND payload_sha256=? AND payload=? AND state='PREPARED' AND expires_at>? ORDER BY created_at LIMIT 1",
                        (group_id,uid,revision,checksum,encoded,stamp)).fetchone()
    if previous:
        return {'review_id':previous[0],'status':'PREPARED','total_paise':payload['candidate']['total_paise'],'checkout_authorization':'NOT_GRANTED'}
    if db.execute("SELECT count(*) FROM group_mixed_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:
        raise groups.GroupConflict('Too many pending mixed reviews.')
    review=secrets.token_urlsafe(24)
    db.execute('INSERT INTO group_mixed_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (review,group_id,uid,revision,encoded,checksum,'PREPARED',None,None,stamp+TTL,stamp))
    return {'review_id':review,'status':'PREPARED','total_paise':payload['candidate']['total_paise'],'checkout_authorization':'NOT_GRANTED'}


def automatic_repair(path,uid,group_id,revision,*,bearer_digest=None,now=None):
    """Discover bounded full-basket alternatives; never mutate selections or approve.

    Existing personal and shared quantities, shared weights and participant locks
    remain fixed. Every candidate goes through the existing rollback-only mixed
    verifier before becoming a normal, unanimous mixed review.
    """
    from backend import allocation_verifier, request_intelligence
    stamp=time.time() if now is None else now
    scan_limit=basket._repair_limit('TWIGGY_MIXED_REPAIR_CANDIDATES',512,4096)
    combination_limit=basket._repair_limit('TWIGGY_MIXED_REPAIR_COMBINATIONS',100,1000)
    tradeoff_limit=basket._repair_limit('TWIGGY_MIXED_REPAIR_TRADEOFF_COMBINATIONS',24,1000)
    alternative_limit=basket._repair_limit('TWIGGY_MIXED_REPAIR_ALTERNATIVES',3,5)
    pool_limit=basket._repair_limit('TWIGGY_MIXED_REPAIR_CHOICES_PER_SELECTION',20,100)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        groups._group(db,uid,group_id,revision,host=True)
        previous=basket._active(db,group_id)
        if not previous:raise groups.GroupConflict('An active shared basket is required.')
        members=_members(db,group_id);before=_personal(db,group_id,members)
        try:
            old=json.loads(previous[1]);shared_items=old['items'] if old.get('schema')==basket.SCHEMA else [{**old,'selection_id':previous[0]}]
            shared_requests=basket._request_items(shared_items)
        except (ValueError,TypeError,KeyError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
        if not shared_requests and old.get('individual_only') is not True:
            raise groups.GroupConflict('An active reviewed basket is required.')
        pending=db.execute("SELECT count(*) FROM group_mixed_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]
        alternative_limit=min(alternative_limit,10-pending)
        if alternative_limit<1:raise groups.GroupConflict('Too many pending mixed reviews.')
        catalog=commerce.catalog(db);counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        listings={d['id']:(r,d) for r in catalog for d in r['dishes'] if counts[d['id']]==1}
        city_by_dish={d['id']:normalized(r['city']) for r in catalog
                      if r.get('open') is True and isinstance(r.get('city'),str) and r['city'].strip()
                      for d in r['dishes'] if d.get('available') is True and counts[d['id']]==1}
        by_city={}
        for dish,city in city_by_dish.items():by_city.setdefault(city,[]).append(dish)
        locks={lock['selection_id'] for lock in basket._locks(db,group_id)}
        member_by_id={m[1]:m[0] for m in members};contexts={}
        personal_units={person['member_id']:sum(item['quantity'] for item in person['items']) for person in before}
        fractional_members={s['member_id'] for item in shared_requests for s in item['shares']}
        for member_uid,member_id,_ in members:
            user=commerce.profile(db,member_uid);conf=commerce.settings(db,member_uid)
            own=groups._requirements(db,member_uid,group_id)
            cuisine=None
            if own['revision']:
                state,_=groups._validated_requirements(own['values'],own['revision'])
                effective=request_intelligence.compose(user,conf,state)
                if effective['status']!='READY' or not shared.verified_quantity(
                        effective['quantity'],personal_units[member_id],member_id in fractional_members):
                    return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_requirements_need_review','checkout_authorization':'NOT_GRANTED'}
                cuisine=normalized(own['values']['cuisine']) if 'cuisine' in own['values'] else None
                levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
                if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
                conf['request_allergens']=effective['allergens']
                for field in ('per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):conf[field]=effective[field]
            contexts[member_id]=(user,{**conf,'budget_paise':10**15},cuisine)
        slots=[]
        for person in before:
            for position,item in enumerate(person['items']):
                slots.append({'kind':'personal','member_id':person['member_id'],'dish_id':item['dish_id'],
                              'position':position,'quantity':item['quantity'],'locked':item['locked'],'affected':[person['member_id']]})
        for item in shared_requests:
            affected=[share['member_id'] for share in item['shares']]
            if any(member not in member_by_id for member in affected):
                return {'status':'NEEDS_CUSTOMER_DECISION','reason':'shared_participant_unavailable','checkout_authorization':'NOT_GRANTED'}
            slots.append({'kind':'shared','selection_id':item['selection_id'],'dish_id':item['dish_id'],
                          'quantity':item['quantity'],'locked':item['selection_id'] in locks,'affected':affected})
        if not slots:
            return {'status':'NEEDS_CUSTOMER_DECISION','reason':'empty_basket','checkout_authorization':'NOT_GRANTED'}
        if len(slots)>20 or sum(slot['quantity'] for slot in slots)>20:
            return {'status':'NEEDS_CUSTOMER_DECISION','reason':'basket_capacity','checkout_authorization':'NOT_GRANTED'}
        if scan_limit<len(slots):raise groups.GroupConflict('Mixed candidate limit is below selection count.')
        scan_per_slot=max(1,scan_limit//len(slots));checks=0
        incomplete=(any(count!=1 for count in counts.values()) or any(
            type(r.get('open')) is not bool or not isinstance(r.get('city'),str) or not r['city'].strip()
            or any(type(d.get('available')) is not bool for d in r['dishes']) for r in catalog))
        unknown=False;options=[]
        for slot in slots:
            raw_cities=[contexts[member][0].get('city') for member in slot['affected']]
            if any(not isinstance(value,str) or not value.strip() for value in raw_cities):
                return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_city_unavailable','checkout_authorization':'NOT_GRANTED'}
            cities={normalized(value) for value in raw_cities}
            if len(cities)!=1 or not next(iter(cities)):
                return {'status':'NEEDS_CUSTOMER_DECISION','reason':'participant_city_unavailable','checkout_authorization':'NOT_GRANTED'}
            city=next(iter(cities))
            if slot['locked']:
                ordered=[slot['dish_id']]
            else:
                local=by_city.get(city,[]);original=listings.get(slot['dish_id'])
                preferred=[contexts[member][2] for member in slot['affected'] if contexts[member][2]]
                def continuity(dish):
                    venue,_=listings[dish]
                    cuisine=venue.get('cuisine')
                    matches=preferred.count(normalized(cuisine)) if isinstance(cuisine,str) else 0
                    return (-matches,_repair_candidate_order(original,listings[dish]))
                # Bound the candidate working set to the verification budget;
                # skipped listings make completeness explicitly unknown.
                choices=heapq.nsmallest(max(0,scan_per_slot-1),
                    (dish for dish in local if dish!=slot['dish_id']),
                    key=continuity)
                if len(local)-(1 if city_by_dish.get(slot['dish_id'])==city else 0)>len(choices):incomplete=True
                ordered=[slot['dish_id']]+choices
            valid=[]
            for position,dish in enumerate(ordered):
                if position>=scan_per_slot:incomplete=True;break
                checks+=1; eligible=True
                listing=listings.get(dish)
                if listing is None:
                    unknown=True
                    continue
                venue,facts=listing
                candidate_catalog=[{**venue,'dishes':[facts]}]
                for member in slot['affected']:
                    user,conf,_=contexts[member]
                    verdict=allocation_verifier.verify(user,conf,candidate_catalog,[{'quantity':slot['quantity'],'requirements':{}}],[dish],allow_multiple_restaurants=True)
                    if verdict['status']=='UNKNOWN':unknown=True
                    if verdict['status']!='VERIFIED':eligible=False;break
                if eligible:
                    valid.append(dish)
                    if len(valid)>=pool_limit:
                        if position+1<len(ordered):incomplete=True
                        break
            if not valid:
                return {'status':'NEEDS_CUSTOMER_DECISION',
                        'reason':'locked_selection_requires_review' if slot['locked'] else 'no_verified_candidate',
                        'candidate_checks':checks,
                        'search_complete':False,'checkout_authorization':'NOT_GRANTED'}
            options.append(valid)
        def priority(indexes):
            changed=[slots[i] for i,value in enumerate(indexes) if options[i][value]!=slots[i]['dish_id']]
            return (len(changed),sum(slot['quantity'] for slot in changed),sum(indexes),indexes)
        start=tuple(0 for _ in slots);heap=[priority(start)];seen={start};tested=0;verified=[]
        reviewed_choices=set()
        while heap and tested<combination_limit and (len(verified)<alternative_limit or tested<tradeoff_limit):
            changes,changed_quantity,_,indexes=heapq.heappop(heap);tested+=1
            # An unchanged assignment can need review for a new price,
            # constraint binding or catalog revision.
            if changes or old.get('schema') == basket.SCHEMA:
                personal=[{'member_id':p['member_id'],'items':[{'dish_id':i['dish_id'],'quantity':i['quantity']} for i in p['items']]} for p in before]
                person_map={p['member_id']:p for p in personal}; shared_by_id={s['selection_id']:dict(s) for s in shared_requests}
                for index,slot in enumerate(slots):
                    chosen=options[index][indexes[index]]
                    if slot['kind']=='personal':
                        person_map[slot['member_id']]['items'][slot['position']]['dish_id']=chosen
                    else:shared_by_id[slot['selection_id']]['dish_id']=chosen
                # A replacement may be another unlocked selection already
                # held by this participant. Aggregate its exact quantities.
                # _desired still rejects any increase to a locked line.
                for person in personal:
                    totals=Counter()
                    for item in person['items']:
                        totals[item['dish_id']]+=item['quantity']
                    person['items']=[{'dish_id':dish,'quantity':quantity} for dish,quantity in sorted(totals.items())]
                try:
                    payload=_payload(db,uid,group_id,revision,personal,list(shared_by_id.values()))
                    identity=basket.digest(payload)
                    personal_changes=sum(options[i][indexes[i]]!=s['dish_id'] for i,s in enumerate(slots) if s['kind']=='personal')
                    shared_changes=sum(options[i][indexes[i]]!=s['dish_id'] for i,s in enumerate(slots) if s['kind']=='shared')
                    if identity not in reviewed_choices:
                        reviewed_choices.add(identity)
                        verified.append({'payload':payload,'changed_personal':personal_changes,'changed_shared':shared_changes,
                                         'changed_quantity':changed_quantity,
                                         'objectives':(changes,changed_quantity,payload['candidate']['total_paise'])})
                except groups.GroupConflict:pass
            for i,index in enumerate(indexes):
                if index+1<len(options[i]):
                    nxt=indexes[:i]+(index+1,)+indexes[i+1:]
                    if nxt not in seen:seen.add(nxt);heapq.heappush(heap,priority(nxt))
        # Preserve diverse discovery-order choices (which reflect listing and
        # restaurant continuity) and reserve one slot for a verified cost/
        # disruption trade-off. Those two objectives cannot measure taste.
        frontier=[entry for entry in verified if not any(
            other['objectives'] != entry['objectives'] and
            all(a <= b for a,b in zip(other['objectives'],entry['objectives']))
            for other in verified)]
        frontier.sort(key=lambda entry:entry['objectives'])
        chosen=verified[:max(0,alternative_limit-1)]
        choice=next((entry for entry in frontier if entry not in chosen),None)
        if choice is not None:chosen.append(choice)
        for entry in verified:
            if len(chosen)>=alternative_limit:break
            if entry not in chosen:chosen.append(entry)
        alternatives=[]
        for entry in chosen:
            review=_store_review(db,uid,group_id,revision,entry['payload'],stamp)
            alternatives.append({**review,'changed_personal':entry['changed_personal'],
                                 'changed_shared':entry['changed_shared'],
                                 'changed_purchased_units':entry['changed_quantity'],
                                 'review_reason':('selection_changes' if entry['changed_quantity'] else 'updated_price_or_evidence'),
                                 'nondominated_among_checked':entry in frontier,
                                 'previous_review_total_paise':old.get('total_paise')})
        return {'status':'PREPARED' if alternatives else 'NEEDS_CUSTOMER_DECISION','alternatives':alternatives,
                'candidate_checks':checks,'combinations_checked':tested,'verified_combinations':len(verified),
                'search_complete':not heap and not incomplete and not unknown and len(verified)<=len(alternatives),
                'ranking':'CONTINUITY_WITH_BOUNDED_TRADEOFF',
                'objectives':['changed_selections','changed_purchased_units','total_paise'],
                'scope':'BOUNDED_CURRENT_CATALOG','checkout_authorization':'NOT_GRANTED'}


def departure_repair(path,uid,group_id,revision,*,target_member_id=None,bearer_digest=None,now=None):
    """A participant or host can request a review without changing membership.

    All current members must approve one complete mixed review. Application
    clears only the departing member's unlocked items and reviewed shares.
    """
    stamp=time.time() if now is None else now
    limit=basket._repair_limit('TWIGGY_MIXED_DEPARTURE_CANDIDATES',128,1000)
    alternative_limit=basket._repair_limit('TWIGGY_MIXED_REPAIR_ALTERNATIVES',3,5)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        group=groups._group(db,uid,group_id,revision,host=target_member_id is not None)
        if target_member_id is None:
            if group[4]!='PARTICIPANT':raise groups.GroupConflict('Choose a participant for this review.')
            member_id=group[5]
        else:
            member_id=groups._id(target_member_id)
            if not db.execute("SELECT 1 FROM collaborative_members_v1 WHERE group_id=? AND member_id=? AND role='PARTICIPANT'",
                              (group_id,member_id)).fetchone():
                raise groups.GroupConflict('Participant unavailable.')
        host=group[0];members=_members(db,group_id);before=_personal(db,group_id,members)
        person=next((entry for entry in before if entry['member_id']==member_id),None)
        if not person:raise groups.GroupConflict('Participant unavailable.')
        if any(item['locked'] for item in person['items']) or any(lock['member_id']==member_id for lock in basket._locks(db,group_id)):
            raise groups.GroupConflict('The participant must unlock their protected selections before departure review.')
        previous=basket._active(db,group_id)
        if not previous:raise groups.GroupConflict('An active shared basket is required.')
        try:
            saved=json.loads(previous[1]);old=saved['items'] if saved.get('schema')==basket.SCHEMA else [{**saved,'selection_id':previous[0]}]
            requests=basket._request_items(old)
        except (ValueError,TypeError,KeyError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
        affected=[index for index,item in enumerate(requests) if any(s['member_id']==member_id for s in item['shares'])]
        if not affected and not person['items']:
            return {'status':'NO_REALLOCATION_REQUIRED','checkout_authorization':'NOT_GRANTED'}
        base=[{**item,'shares':[dict(share) for share in item['shares'] if share['member_id']!=member_id]} for item in requests]
        converted=[item for item in base if len(item['shares'])==1]
        if any(len(item['shares'])<1 for item in base):
            return {'status':'NEEDS_CUSTOMER_DECISION','reason':'fewer_than_two_shared_owners',
                    'message':'A shared selection has no remaining owner. Review this basket explicitly before departure.',
                    'checkout_authorization':'NOT_GRANTED'}
        # Conversion may not destroy any participant's shared lock. Their
        # owner must release it explicitly before a new review is requested.
        if any(lock['selection_id'] in {item['selection_id'] for item in converted} for lock in basket._locks(db,group_id)):
            raise groups.GroupConflict('A protected shared selection cannot be converted. Ask its owner to unlock it.')
        personal=[{'member_id':entry['member_id'],'items':[] if entry['member_id']==member_id else
                   [{'dish_id':item['dish_id'],'quantity':item['quantity']} for item in entry['items']]} for entry in before]
        for item in converted:
            owner=next(entry for entry in personal if entry['member_id']==item['shares'][0]['member_id'])
            existing=next((choice for choice in owner['items'] if choice['dish_id']==item['dish_id']),None)
            if existing:existing['quantity']+=item['quantity']
            else:owner['items'].append({'dish_id':item['dish_id'],'quantity':item['quantity']})
        converted_ids={item['selection_id'] for item in converted}
        base=[item for item in base if item['selection_id'] not in converted_ids]
        # Reindex after removing selections converted to personal ownership.
        affected=[index for index,item in enumerate(base) if any(
            old_item['selection_id']==item['selection_id'] and any(s['member_id']==member_id for s in old_item['shares']) for old_item in requests)]
        pending=db.execute("SELECT count(*) FROM group_mixed_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]
        alternative_limit=min(alternative_limit,10-pending)
        if alternative_limit<1:raise groups.GroupConflict('Too many pending mixed reviews.')
        alternatives=[];checked=0
        for items in _departure_candidates(base,affected):
            if checked>=limit:break
            checked+=1
            try:
                payload=_payload(db,host,group_id,revision,personal,items,departure_member_id=member_id,
                                 host_removal=target_member_id is not None)
                alternatives.append(_store_review(db,host,group_id,revision,payload,stamp))
                if len(alternatives)>=alternative_limit:break
            except groups.GroupConflict:continue
        return {'status':'PREPARED' if alternatives else 'NEEDS_CUSTOMER_DECISION','alternatives':alternatives,
                'candidates_checked':checked,'search_complete':False,'checkout_authorization':'NOT_GRANTED',
                'message':'All current participants must review and approve. Departure is a separate action after application.'}


def _review(db,uid,group_id,review_id,now,*,host=False):
    groups._id(group_id);groups._id(review_id)
    member=db.execute('SELECT role,member_id,selection_revision FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
    row=db.execute('SELECT host_user_id,group_revision,payload,payload_sha256,state,result_revision,basket_id,expires_at FROM group_mixed_reviews_v1 WHERE group_id=? AND review_id=?',(group_id,review_id)).fetchone()
    if not member or not row or (host and member[0]!='HOST'):raise groups.GroupConflict('Mixed review unavailable.')
    if row[4]=='COMMITTED':return member,row,None
    if row[4]!='PREPARED' or now>=row[7]:raise groups.GroupConflict('Mixed review expired.')
    try:
        payload=json.loads(row[2])
        if payload['schema']!=SCHEMA or basket.digest(payload)!=row[3]:raise ValueError()
        request=[{'member_id':p['member_id'],'items':[{'dish_id':i['dish_id'],'quantity':i['quantity']} for i in p['items']]} for p in payload['after_personal']]
        current=_payload(db,row[0],group_id,row[1],request,basket._request_items(payload['candidate']['items']),
                         departure_member_id=payload.get('departure_member_id'),host_removal=payload.get('host_removal') is True)
        if current!=payload:raise ValueError()
        return member,row,payload
    except (KeyError,TypeError,ValueError,groups.GroupConflict):raise groups.GroupConflict('Mixed review is stale or unavailable.') from None


def _consent_catalog(catalog):
    listings={}
    counts=Counter()
    for venue in catalog:
        for dish in venue['dishes']:
            counts[dish['id']]+=1
            allergens=dish.get('allergens')
            allergen_set=(tuple(sorted(set(allergens))) if isinstance(allergens,list)
                          and all(isinstance(value,str) for value in allergens) else None)
            safety=(dish.get('kind'),dish.get('jain_friendly'),allergen_set,
                    dish.get('spice_level'),dish.get('prep_minutes'),
                    venue.get('open'),dish.get('available'),dish.get('availability_source'))
            # Distinct listings with missing allergen facts cannot establish
            # equivalent exposure for the group.
            if allergen_set is None:
                safety=(*safety,dish['id'])
            listings[dish['id']]=(venue['id'],dish.get('price_paise'),safety)
    return {ident:value for ident,value in listings.items() if counts[ident]==1}


def _consent_facts(payload, member_id, listings):
    """Project the obligation a participant may explicitly allow to carry."""
    if payload.get('departure_member_id') == member_id:
        return None
    candidate=payload['candidate']
    personal=next((p for p in payload['after_personal'] if p['member_id']==member_id),None)
    if personal is None:
        return None
    partitions={}
    safety_counts=Counter()
    for item in [*candidate['personal_items'],*candidate['items']]:
        ident=item['dish_id']
        if ident not in listings:
            return None
        venue,price,safety=listings[ident]
        if type(price) is not int or price<0 or price*item['quantity']!=item['subtotal_paise']:
            return None
        subtotal,quantity=partitions.get(venue,(0,0))
        partitions[venue]=(subtotal+item['subtotal_paise'],quantity+item['quantity'])
        safety_counts[(venue,safety)]+=item['quantity']
    if sum(subtotal for subtotal,_ in partitions.values())!=candidate['total_paise']:
        return None
    return (
        payload['schema'],payload['group_id'],payload['host_user_id'],payload['group_revision'],
        payload['bindings'],payload['account_fingerprint'],payload['previous'],
        personal,candidate['items'],candidate.get('locks',[]),candidate.get('individual_only'),
        candidate['total_paise'],partitions,safety_counts,
        payload.get('departure_member_id'), payload.get('host_removal') is True,
        payload.get('conversions',[]),
    )


def _equivalent_consent(prior, current, member_id, listings):
    try:
        facts=_consent_facts(prior,member_id,listings)
        return facts is not None and facts==_consent_facts(current,member_id,listings)
    except (KeyError,TypeError,ValueError):
        return False


def unchanged_departure_obligation(payload, member_id, listings):
    """Compare a survivor's obligations before and after the reviewed departure."""
    if _consent_facts(payload,member_id,listings) is None:
        return False
    before=next((entry for entry in payload['before_personal'] if entry['member_id']==member_id),None)
    after=next((entry for entry in payload['after_personal'] if entry['member_id']==member_id),None)
    if before is None or before!=after:
        return False

    return (basket.participant_shares(payload['before_shared'],member_id)
            == basket.participant_shares(payload['candidate']['items'],member_id))


def _applied_consent(db,payload,stamp,listings,*,active=True):
    """Compare the active approval's frozen obligations to this verified repair."""
    host,group_id=payload['host_user_id'],payload['group_id']
    previous=db.execute('SELECT selection_id,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=?',
                        (group_id,payload['previous']['selection_id'])).fetchone()
    if (not previous or sha256(previous[1].encode()).hexdigest()!=payload['previous']['digest']
            or payload.get('departure_member_id')):
        return None
    revision=payload['group_revision']+(not active)
    source=basket.repair_consent_source(db,host,group_id,revision,previous,stamp,active=active)
    if not source:
        return None
    source_id,checksum,expiry,approved,owners,version=source
    # During review, changed personal selections have not been written. Only
    # compare unchanged participants, using the pre-change membership vector
    # to exclude the other participants' prospective selection revisions.
    current=basket.repair_obligations(db,group_id,payload['candidate'],listings=listings,
                                     before_members=payload['bindings']['members'],version=version)
    unchanged={before['member_id'] for before,after in zip(payload['before_personal'],payload['after_personal'])
               if before==after}
    members={m for m,_,_ in owners if m in unchanged and m in current and current[m]==approved.get(m)}
    return {'source_review_id':source_id,'source_payload_sha256':checksum,'expires_at':expiry,'members':sorted(members)}


def _effective_approvals(db,review_id,payload,checksum,stamp,listings):
    wanted={(p['member_id'],p['user_id'],p['selection_revision'],checksum) for p in payload['before_personal']}
    direct=set(db.execute('SELECT member_id,user_id,selection_revision,payload_sha256 FROM group_mixed_approvals_v1 WHERE review_id=?',
                          (review_id,)).fetchall())
    if not direct<=wanted:
        raise groups.GroupConflict('Approval evidence changed.')
    declined={row[0] for row in db.execute("SELECT member_id FROM group_mixed_consent_scope_v1 WHERE review_id=? AND scope='DECLINED'",(review_id,))}
    missing={entry[0]:entry for entry in wanted-direct if entry[0] not in declined}
    carried={}
    if not missing:
        return direct,carried,None
    candidates=db.execute("""
        SELECT a.member_id,a.user_id,a.selection_revision,a.approved_at,r.review_id,r.payload,r.payload_sha256
        FROM group_mixed_reviews_v1 r
        JOIN group_mixed_approvals_v1 a ON a.review_id=r.review_id AND a.payload_sha256=r.payload_sha256
        JOIN group_mixed_consent_scope_v1 s ON s.review_id=r.review_id AND s.member_id=a.member_id
        WHERE r.group_id=? AND r.group_revision=? AND r.state='PREPARED' AND r.expires_at>?
          AND r.review_id<>? AND s.scope='EQUIVALENT'
        ORDER BY a.approved_at DESC,r.review_id
        """,(payload['group_id'],payload['group_revision'],stamp,review_id)).fetchall()
    for member_id,user_id,selection_revision,approved_at,source_id,raw,source_hash in candidates:
        expected=missing.get(member_id)
        if expected is None or (user_id,selection_revision)!=expected[1:3]:
            continue
        try:
            source=json.loads(raw)
            if basket.digest(source)!=source_hash or not _equivalent_consent(source,payload,member_id,listings):
                continue
        except (ValueError,TypeError):
            continue
        carried[member_id]=(expected,source_id,source_hash,approved_at)
        del missing[member_id]
    applied=_applied_consent(db,payload,stamp,listings) if missing else None
    if applied:
        applied['members']=[member for member in applied['members'] if member in missing]
    return direct,carried,applied if applied and applied['members'] else None


def inspect(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);member,row,payload=_review(db,uid,group_id,review_id,stamp)
        if payload is None:return {'status':'COMMITTED','review_id':review_id,'group_revision':row[5],'checkout_authorization':'NOT_GRANTED'}
        before=next(x for x in payload['before_personal'] if x['member_id']==member[1]);after=next(x for x in payload['after_personal'] if x['member_id']==member[1])
        def shared_view(items):
            return [{'selection_id':item['selection_id'],'dish_id':item['dish_id'],'quantity':item['quantity'],
                     'subtotal_paise':item['subtotal_paise'],'total_weight':sum(s['weight'] for s in item['shares']),
                     'my_share':next((s for s in item['shares'] if s['member_id']==member[1]),None)} for item in items]
        catalog=commerce.catalog(db); indexed={}; counts={}
        for restaurant in catalog:
            for dish in restaurant['dishes']:
                counts[dish['id']]=counts.get(dish['id'],0)+1; indexed[dish['id']]=dish
        def personal_total(items):
            if any(counts.get(item['dish_id'])!=1 or type(indexed[item['dish_id']].get('price_paise')) is not int
                   or indexed[item['dish_id']]['price_paise']<0 for item in items):return None
            return sum(indexed[item['dish_id']]['price_paise']*item['quantity'] for item in items)
        old_shared=shared_view(payload['before_shared']);new_shared=shared_view(payload['candidate']['items'])
        old_personal_total=personal_total(before['items']);new_personal_total=personal_total(after['items'])
        def own_total(personal,items):
            return None if personal is None else personal+sum(item['my_share']['cost_paise'] for item in items if item['my_share'])
        listings=_consent_catalog(catalog)
        direct,carried,applied=_effective_approvals(db,review_id,payload,row[3],stamp,listings)
        carried_members=set(carried)|set(applied['members'] if applied else ())
        approved={entry[0] for entry in direct}|carried_members
        return {'status':'PREPARED','review_id':review_id,'before_personal':before['items'],'after_personal':after['items'],
                'departure_member_id':payload.get('departure_member_id'),
                'host_removal':payload.get('host_removal') is True,
                'conversions':[{key:value for key,value in item.items() if key!='previous_shares'}
                               for item in payload.get('conversions',[])],
                'personal_changes':[{'member_id':old['member_id'],'mine':old['member_id']==member[1],
                    'before_items':old['items'],'after_items':new['items']} for old,new in zip(payload['before_personal'],payload['after_personal'])],
                'before_shared':old_shared,'after_shared':new_shared,
                'my_before_paise':own_total(old_personal_total,old_shared),'my_after_paise':own_total(new_personal_total,new_shared),
                'before_price_basis':'CURRENT_LISTED_PERSONAL_AND_PREVIOUS_SHARED',
                'total_paise':payload['candidate']['total_paise'],'approval_required':member[1] not in approved,
                'approval_carried':member[1] in carried_members,
                'equivalent_scope_available':_consent_facts(payload,member[1],listings) is not None,
                'all_approved':len(approved)==len(payload['before_personal']),'checkout_authorization':'NOT_GRANTED'}


def approve(path,uid,group_id,review_id,*,allow_equivalent=False,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);member,row,payload=_review(db,uid,group_id,review_id,stamp)
        if payload is None:raise groups.GroupConflict('Mixed review is no longer pending.')
        if allow_equivalent and _consent_facts(payload,member[1],_consent_catalog(commerce.catalog(db))) is None:
            raise groups.GroupConflict('This review requires exact approval.')
        db.execute('INSERT OR IGNORE INTO group_mixed_approvals_v1 VALUES(?,?,?,?,?,?)',(review_id,member[1],uid,member[2],row[3],stamp))
        db.execute('DELETE FROM group_mixed_consent_scope_v1 WHERE review_id=? AND member_id=?',(review_id,member[1]))
        if allow_equivalent:
            db.execute("INSERT INTO group_mixed_consent_scope_v1 VALUES(?,?,'EQUIVALENT')",(review_id,member[1]))
        return {'status':'APPROVED','checkout_authorization':'NOT_GRANTED'}


def revoke_approval(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);member,_,payload=_review(db,uid,group_id,review_id,stamp)
        if payload is None:raise groups.GroupConflict('Mixed review is no longer pending.')
        db.execute('DELETE FROM group_mixed_approvals_v1 WHERE review_id=? AND user_id=?',(review_id,uid))
        db.execute("INSERT OR REPLACE INTO group_mixed_consent_scope_v1 VALUES(?,?,'DECLINED')",(review_id,member[1]))
        return {'status':'REVOKED','checkout_authorization':'NOT_GRANTED'}


def list_reviews(path,uid,group_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);groups._group(db,uid,group_id)
        rows=db.execute("SELECT review_id FROM group_mixed_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>? ORDER BY created_at DESC LIMIT 10",(group_id,stamp)).fetchall()
        return {'review_ids':[row[0] for row in rows]}


def apply(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);member,row,payload=_review(db,uid,group_id,review_id,stamp,host=True)
        if payload is None:
            group=groups._group(db,uid,group_id,host=True)
            current=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND selection_id=? AND active=1',(group_id,row[6])).fetchone()
            try:
                if not current or group[1]!=row[5] or current[2]!=row[5]:raise ValueError()
                quote=json.loads(current[3]);basket.capture(db,uid,group_id,row[5],current,quote,stamp)
            except (ValueError,TypeError,KeyError,groups.GroupConflict):raise groups.GroupConflict('Applied basket needs reconciliation.') from None
            return {'status':'APPLIED','group_revision':row[5],'basket_id':row[6],'replayed':True,'checkout_authorization':'NOT_GRANTED'}
        direct,carried,applied=_effective_approvals(db,review_id,payload,row[3],stamp,_consent_catalog(commerce.catalog(db)))
        applied_members=set(applied['members'] if applied else ())
        wanted={(x['member_id'],x['user_id'],x['selection_revision'],row[3]) for x in payload['before_personal']}
        if direct|{entry[0] for entry in carried.values()}|{entry for entry in wanted if entry[0] in applied_members}!=wanted:
            raise groups.GroupConflict('Every participant must approve the mixed basket.')
        for member_id,(_,source_id,source_hash,approved_at) in carried.items():
            db.execute('INSERT INTO group_mixed_carried_approvals_v1 VALUES(?,?,?,?,?,?)',
                       (review_id,member_id,source_id,source_hash,approved_at,stamp))
        _change_personal(db,group_id,payload['before_personal'],payload['after_personal'])
        candidate=basket._compute(db,uid,group_id,row[1],basket._request_items(payload['candidate']['items']),allow_empty=payload['candidate'].get('individual_only') is True)
        if candidate!=payload['candidate']:raise groups.GroupConflict('Candidate changed. Review again.')
        old=basket._active(db,group_id)
        if not old or old[0]!=payload['previous']['selection_id'] or sha256(old[1].encode()).hexdigest()!=payload['previous']['digest']:
            raise groups.GroupConflict('Basket changed. Review again.')
        standard={'schema':basket.SCHEMA,'basket':candidate,'previous':payload['previous'],
                  'mixed_source':{'review_id':review_id,'payload_sha256':row[3]}}
        standard['repair_obligations']=basket.repair_obligations(db,group_id,candidate)
        standard['repair_obligation_version']=2
        expiry=row[7]
        if applied:
            standard['departure_consent']=applied
            expiry=min(expiry,applied['expires_at'])
        standard_id=secrets.token_urlsafe(24);checksum=basket.digest(standard)
        db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                   (standard_id,group_id,uid,row[1],checksum,basket.canonical(standard),'PREPARED',expiry,stamp))
        # Preserve evidence of the actual mixed approvals separately. This
        # derived review represents precisely the same verified resulting facts.
        eligible=set(applied_members)
        eligible.update(member_id for member_id, in db.execute(
            "SELECT member_id FROM group_mixed_consent_scope_v1 WHERE review_id=? AND scope='EQUIVALENT'",(review_id,)))
        derived=_members(db,group_id)
        opted=[(member_id,user_id,revision) for user_id,member_id,revision in derived if member_id in eligible]
        basket.store_equivalent_approvals(db,uid,group_id,row[1],standard_id,opted,stamp)
        for user_id,member_id,revision in derived:
            if member_id not in eligible:
                db.execute('INSERT INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',(standard_id,member_id,user_id,revision,stamp))
        db.execute('UPDATE group_fractional_selections_v1 SET active=0 WHERE selection_id=? AND group_id=? AND active=1',(old[0],group_id))
        if db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[1])).rowcount!=1:
            raise groups.GroupConflict('Group changed.')
        newrev=row[1]+1;computed=basket._compute(db,uid,group_id,newrev,basket._request_items(candidate['items']),allow_empty=candidate.get('individual_only') is True)
        if any(computed.get(k)!=candidate.get(k) for k in ('items','personal_items','personal_subtotal_paise','total_paise','locks','individual_only')):
            raise groups.GroupConflict('Basket changed. Review again.')
        bid=secrets.token_urlsafe(24)
        db.execute('INSERT INTO group_fractional_selections_v1(selection_id,group_id,review_id,group_revision,quote_json,created_at) VALUES(?,?,?,?,?,?)',
                   (bid,group_id,standard_id,newrev,basket.canonical(computed),stamp))
        # The checkout's existing verifier rechecks all resulting participant
        # policies, exact allocations, locks and resulting revision bindings.
        if db.execute("UPDATE group_mixed_reviews_v1 SET state='COMMITTED',result_revision=?,basket_id=? WHERE review_id=? AND state='PREPARED'",(newrev,bid,review_id)).rowcount!=1:
            raise groups.GroupConflict('Review changed.')
        selection=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE selection_id=?',(bid,)).fetchone()
        basket.capture(db,uid,group_id,newrev,selection,computed,stamp)
        return {'status':'APPLIED','group_revision':newrev,'basket_id':bid,'replayed':False,'checkout_authorization':'NOT_GRANTED'}


def verify_committed(db,group_id,basket_id,review_id,quote):
    """Recheck source consents before accepting a derived mixed checkout.

    Returns True for ordinary shared baskets without a mixed source. Records
    are protected by the same transactional SQLite authority as the basket.
    """
    try:
        standard=db.execute('SELECT quote_json,quote_id,created_at,expires_at FROM group_shared_reviews_v1 WHERE group_id=? AND review_id=?',(group_id,review_id)).fetchone()
        if not standard:return False
        evidence=json.loads(standard[0])
        if basket.digest(evidence)!=standard[1]:return False
        marker=evidence.get('mixed_source')
        row=db.execute('SELECT review_id,payload,payload_sha256,state,result_revision FROM group_mixed_reviews_v1 WHERE group_id=? AND basket_id=?',(group_id,basket_id)).fetchone()
        if marker is None:return row is None
        if (not isinstance(marker,dict) or set(marker)!={'review_id','payload_sha256'} or not row or
            marker!={'review_id':row[0],'payload_sha256':row[2]}):return False
        payload=json.loads(row[1]);before=payload['before_personal'];after=payload['after_personal']
        if (payload['schema']!=SCHEMA or payload['group_id']!=group_id or basket.digest(payload)!=row[2] or row[3]!='COMMITTED'
            or row[4]!=payload['group_revision']+1 or len(before)!=len(after)):
            return False
        if any(payload['candidate'].get(key)!=quote.get(key) for key in ('items','personal_items','personal_subtotal_paise','total_paise','locks','individual_only')):return False
        expected={(entry['member_id'],entry['user_id'],entry['selection_revision'],row[2]) for entry in before}
        actual=set(db.execute('SELECT member_id,user_id,selection_revision,payload_sha256 FROM group_mixed_approvals_v1 WHERE review_id=?',(row[0],)).fetchall())
        carried=db.execute("""
            SELECT c.member_id,c.source_review_id,c.source_payload_sha256,c.source_approved_at,c.carried_at,
                   source.payload,source.payload_sha256,source.created_at,source.expires_at
            FROM group_mixed_carried_approvals_v1 c
            JOIN group_mixed_reviews_v1 source ON source.review_id=c.source_review_id
            WHERE c.review_id=?
            """,(row[0],)).fetchall()
        carried_members=set()
        if carried:
            listings=_consent_catalog(commerce.catalog(db))
            for member_id,source_id,checksum,approved_at,carried_at,raw,stored_hash,created,expires in carried:
                source=json.loads(raw)
                if (source_id==row[0] or checksum!=stored_hash or basket.digest(source)!=checksum or
                    not created<=approved_at<=carried_at<expires or
                    not _equivalent_consent(source,payload,member_id,listings)):
                    return False
                carried_members.add(member_id)
        applied=evidence.get('departure_consent')
        if applied:
            proven=_applied_consent(db,payload,standard[2],_consent_catalog(commerce.catalog(db)),active=False)
            if (not proven or standard[3]>proven['expires_at'] or not applied['members']
                    or {key:value for key,value in applied.items() if key!='members'} !=
                       {key:value for key,value in proven.items() if key!='members'}
                    or not set(applied['members'])<=set(proven['members'])
                    or carried_members.intersection(applied['members'])):
                return False
            carried_members.update(applied['members'])
        if any(entry[0] in carried_members for entry in actual):return False
        if actual|{entry for entry in expected if entry[0] in carried_members}!=expected:return False
        if any(old['member_id']!=new['member_id'] or old['user_id']!=new['user_id'] or old['selection_revision']!=new['selection_revision'] for old,new in zip(before,after)):return False
        expected_derived={(old['member_id'],old['user_id'],old['selection_revision']+(old['items']!=new['items'])) for old,new in zip(before,after)}
        actual_derived=set(db.execute('SELECT member_id,user_id,selection_revision FROM group_shared_review_approvals_v1 WHERE review_id=?',(review_id,)).fetchall())
        return expected_derived==actual_derived
    except (AttributeError,ValueError,KeyError,TypeError,groups.GroupConflict):return False
