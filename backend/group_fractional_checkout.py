"""Independent, explicitly authorized local fractional group checkout.

This path never turns a quote into order authority. It revalidates a persisted
participant-approved selection and current group facts in the same SQLite
transaction as preview and placement. Evidence is historical and unsigned.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time

from backend import allocation_verifier, collaborative_groups as groups, commerce, group_decision_receipts, group_proposals, group_shared_dishes as shared, request_intelligence
from backend.dev_api import connect


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(value):return sha256(value.encode()).hexdigest()


def _snapshot(catalog,participants,selection):
    counts=Counter(d['id'] for r in catalog for d in r['dishes'])
    index={d['id']:(r,d) for r in catalog for d in r['dishes']}
    quantities=Counter()
    for member in participants:
        for item in member['items']:quantities[item['dish_id']]+=item['quantity']
    if selection is not None:quantities[selection['dish_id']]+=selection['quantity']
    if not quantities or any(counts[d]!=1 for d in quantities):raise ValueError('Unknown catalog item')
    items=[]
    for identifier,quantity in sorted(quantities.items()):
        restaurant,dish=index[identifier]
        item={'dish_id':identifier,'name':dish['name'],'restaurant_id':restaurant['id'],'restaurant_name':restaurant['name'],
              'quantity':quantity,'unit_price_paise':dish['price_paise'],'kind':dish['kind'],
              'jain_friendly':dish.get('jain_friendly'),'allergens':dish.get('allergens')}
        if type(dish.get('spice_level')) is int and 1<=dish['spice_level']<=5:item['spice_level']=dish['spice_level']
        if isinstance(restaurant.get('cuisine'),str):item['restaurant_cuisine']=restaurant['cuisine']
        items.append(item)
    total=sum(i['quantity']*i['unit_price_paise'] for i in items)
    result={'items':items,'total_paise':total,'subtotal_paise':total,'fees':'not modelled',
            'simulated':True,'group_order':True,'fractional_shared':selection is not None}
    restaurants=sorted({i['restaurant_id'] for i in items})
    if len(restaurants)>1:
        partitions=[]
        for restaurant in restaurants:
            selected=[i for i in items if i['restaurant_id']==restaurant]
            partitions.append({'restaurant_id':restaurant,'items':selected,
                               'subtotal_paise':sum(i['quantity']*i['unit_price_paise'] for i in selected)})
        result.update(restaurant_policy='MULTIPLE_SIMULATED',restaurant_partitions=partitions,
                      partition_semantics='ATOMIC_LOCAL_PERSISTENCE_NO_MERCHANT_COMMITMENT')
    return result


def _capture(db,uid,group_id,revision,*,now=None):
    group=groups._group(db,uid,group_id,revision,host=True)
    row=db.execute('SELECT selection_id,review_id,group_revision,quote_json FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
    if not row or row[2]!=revision:raise groups.GroupConflict('Shared selection needs review.')
    review=db.execute("SELECT state,expires_at FROM group_shared_reviews_v1 WHERE review_id=? AND group_id=?",(row[1],group_id)).fetchone()
    if not review or review[0]!='PREPARED' or (time.time() if now is None else now)>=review[1]:raise groups.GroupConflict('Shared approvals expired. Request a new review.')
    try:quote=json.loads(row[3])
    except (TypeError,ValueError):raise groups.GroupConflict('Shared selection unavailable.') from None
    if quote.get('schema')=='SHARED_BASKET_V22':
        from backend import group_shared_basket
        return group_shared_basket.capture(db,uid,group_id,revision,row,quote,time.time() if now is None else now)
    if not shared._fractional_current(db,group_id,uid,revision,row[1],quote):raise groups.GroupConflict('Shared selection changed. Review again.')
    full=commerce.catalog(db);selected={quote['dish_id']};members=[]
    for member_uid,member_id,budget in db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
        personal=[{'dish_id':d,'quantity':q,'locked':bool(l)} for d,q,l in db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall()]
        selected.update(i['dish_id'] for i in personal)
        user=commerce.profile(db,member_uid);conf=commerce.settings(db,member_uid)
        own=groups._requirements(db,member_uid,group_id)
        required_quantity=None
        if own['revision']:
            state,_=groups._validated_requirements(own['values'],own['revision']);effective=request_intelligence.compose(user,conf,state)
            required_quantity=effective['quantity']
            has_share=any(s['member_id']==member_id for s in quote['shares'])
            if effective['status']!='READY' or not shared.verified_quantity(
                    required_quantity,sum(item['quantity'] for item in personal),has_share):
                raise groups.GroupConflict('Participant requirements need review.')
            levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
            if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
            conf['request_allergens']=effective['allergens']
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):conf[field]=effective[field]
        if budget is not None:conf['budget_paise']=min(budget,conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100)
        safe_user={k:user.get(k) for k in ('diet','allergens','budget','city')}
        safe_user.update({k:user.get(k) if conf.get('max_eta_minutes') is not None else None for k in ('latitude','longitude')})
        members.append({'member_id':member_id,'user_id':member_uid,'policy':safe_user,'constraints':conf,'items':personal,
                        **({'required_quantity':required_quantity} if required_quantity is not None else {})})
    occurrences=Counter(d['id'] for r in full for d in r['dishes'])
    if any(occurrences[d]!=1 for d in selected):raise groups.GroupConflict('Catalog facts unavailable.')
    catalog=[]
    for restaurant in full:
        chosen=[{k:d[k] for k in (*group_decision_receipts._DISH,'name') if k in d} for d in restaurant['dishes'] if d['id'] in selected]
        if chosen:catalog.append({**{k:restaurant[k] for k in (*group_decision_receipts._RESTAURANT,'name','cuisine') if k in restaurant},'dishes':chosen})
    approvals=[{'member_id':m,'user_id':u,'selection_revision':r} for m,u,r in db.execute('SELECT member_id,user_id,selection_revision FROM group_shared_review_approvals_v1 WHERE review_id=? ORDER BY member_id',(row[1],))]
    evidence={'version':1,'group_id':group_id,'selection_id':row[0],'group_revision':revision,
              'bindings':quote['bindings'],'shared_budget_paise':group[2],'allow_multiple_restaurants':groups.multiple_restaurants(db,group_id),
              'participants':members,'catalog':catalog,'selection':{'dish_id':quote['dish_id'],'quantity':quote['quantity'],
              'shares':quote['shares'],'subtotal_paise':quote['subtotal_paise']},'approvals':approvals}
    if quote.get('replacement'):evidence['repair']=quote['replacement']
    evidence['snapshot']=_snapshot(catalog,members,evidence['selection'])
    if evidence['snapshot']['total_paise']!=quote['proposed_group_subtotal_paise'] or not verify(evidence):
        raise groups.GroupConflict('Shared basket could not be independently verified.')
    return evidence


def verify(e):
    """Independently recompute eligibility, exact purchase units and costs."""
    if not isinstance(e,dict):return False
    if e.get('version')==2:
        from backend import group_shared_basket
        return group_shared_basket.verify(e)
    try:
        if e['version']!=1 or type(e['allow_multiple_restaurants']) is not bool:return False
        participants=e['participants'];catalog=e['catalog'];selection=e['selection'];shares=selection['shares']
        if not isinstance(participants,list) or not 1<=len(participants)<=20:return False
        if len({m['member_id'] for m in participants})!=len(participants) or len({m['user_id'] for m in participants})!=len(participants):return False
        index={d['id']:(r,d) for r in catalog for d in r['dishes']}; counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        identifier=selection['dish_id'];qty=selection['quantity']
        if counts[identifier]!=1 or type(qty) is not int or not 1<=qty<=20:return False
        price=index[identifier][1]['price_paise']
        if type(price) is not int or price<0 or selection['subtotal_paise']!=price*qty:return False
        expected=shared.allocate_cost(price*qty,[{'member_id':s['member_id'],'weight':s['weight']} for s in shares])
        if expected!=shares:return False
        allocations={s['member_id']:s['cost_paise'] for s in shares}
        members={m['member_id']:m for m in participants}
        if not set(allocations)<=set(members):return False
        affected=set(allocations)
        if 'repair' in e:
            repair=e['repair'];prior=repair['shares']
            if (not isinstance(repair['selection_id'],str) or not isinstance(repair['dish_id'],str)
                or type(repair['quantity']) is not int or not 1<=repair['quantity']<=20
                or shared.allocate_cost(repair['subtotal_paise'],[{'member_id':s['member_id'],'weight':s['weight']} for s in prior])!=prior):return False
            affected.update(s['member_id'] for s in prior)
        if not affected<=set(members):return False
        required={(m['member_id'],m['user_id']) for m in participants if m['member_id'] in affected}
        approvals=e['approvals']
        if not isinstance(approvals,list) or len(approvals)!=len(required) or {(a['member_id'],a['user_id']) for a in approvals}!=required or any(type(a['selection_revision']) is not int for a in approvals):return False
        revisions={b['member_id']:b['selection_revision'] for b in e['bindings']['members']}
        if set(revisions)!=set(members) or any(revisions.get(a['member_id'])!=a['selection_revision'] for a in approvals):return False
        restaurants=set();physical=qty
        for member in participants:
            if type(member['user_id']) is not int:return False
            personal=member['items']; names=[i['dish_id'] for i in personal]
            if len(set(names))!=len(names) or any(counts[d]!=1 for d in names):return False
            if any(type(i['quantity']) is not int or not 1<=i['quantity']<=20 or type(i['locked']) is not bool for i in personal):return False
            physical+=sum(i['quantity'] for i in personal)
            slots=[{'quantity':i['quantity'],'requirements':{}} for i in personal];assignment=list(names)
            personal_cost=sum(index[i['dish_id']][1]['price_paise']*i['quantity'] for i in personal)
            if member['member_id'] in allocations:slots.append({'quantity':qty,'requirements':{}});assignment.append(identifier)
            restaurants.update(index[d][0]['id'] for d in assignment)
            conf=member['constraints'];user=member['policy']
            if not shared.verified_quantity(member.get('required_quantity'),sum(i['quantity'] for i in personal),
                                            member['member_id'] in allocations):return False
            budget=conf.get('budget_paise') if conf.get('budget_paise') is not None else user['budget']*100
            if type(budget) is not int or personal_cost+allocations.get(member['member_id'],0)>budget:return False
            if slots:
                result=allocation_verifier.verify(user,{**conf,'budget_paise':10**15},catalog,slots,assignment,allow_multiple_restaurants=e['allow_multiple_restaurants'])
                if result['status']!='VERIFIED':return False
        if physical>20 or (not e['allow_multiple_restaurants'] and len(restaurants)>1):return False
        calculated=_snapshot(catalog,participants,selection)
        if calculated!=e['snapshot']:return False
        return e['shared_budget_paise'] is None or calculated['total_paise']<=e['shared_budget_paise']
    except (KeyError,TypeError,ValueError,OverflowError,groups.GroupConflict):return False


def preview(path,uid,bearer,session,group_id,revision,*,now=None):
    if not isinstance(session,str) or not session:raise groups.GroupConflict('Session unavailable.')
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');group_proposals._actor(db,uid,bearer)
        evidence=_capture(db,uid,group_id,revision,now=now); snapshot=evidence['snapshot']
        if db.execute("SELECT count(*) FROM group_fractional_checkouts_v1 WHERE group_id=? AND state IN ('REVIEW','HIGH_VALUE') AND expires_at>?",(group_id,now)).fetchone()[0]>=10:
            raise groups.GroupConflict('Too many active checkout reviews.')
        checkout=secrets.token_urlsafe(24);confirmation=sha256(secrets.token_bytes(32)).hexdigest();expires=now+commerce.PREVIEW_TTL_SECONDS
        snap=canonical(snapshot);data=canonical(evidence)
        db.execute('INSERT INTO confirmations(token_hash,user_id,snapshot,expires_at,consumed) VALUES(?,?,?,?,0)',(confirmation,uid,snap,expires))
        db.execute('INSERT INTO group_fractional_checkouts_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (checkout,group_id,evidence['selection_id'],uid,revision,snap,data,digest(data),canonical(getattr(db,'recovery_binding',None)),digest(session),digest(bearer),confirmation,'REVIEW',expires,None,now))
        return {'status':'REVIEW','checkout_id':checkout,'snapshot':snapshot,'expires_at':expires,
                'high_value_approval_required':snapshot['total_paise']>commerce.HIGH_VALUE_PAISE,
                'simulated':True,'authorization':'NOT_GRANTED'}


def _committed(db,group_id,checkout_id,order_id,uid,confirmation):
    row=db.execute('''SELECT c.snapshot,c.evidence,c.evidence_sha256 FROM group_fractional_checkouts_v1 c
       JOIN orders o ON o.id=c.order_id JOIN confirmations f ON f.token_hash=o.confirmation_hash
       JOIN group_order_outbox_v1 x ON x.order_id=o.id
       WHERE c.group_id=? AND c.checkout_id=? AND c.host_user_id=? AND c.order_id=? AND c.state='COMMITTED'
       AND o.user_id=? AND o.confirmation_hash=? AND f.user_id=? AND f.consumed=1
       AND f.snapshot=o.snapshot AND c.snapshot=o.snapshot''',(group_id,checkout_id,uid,order_id,uid,confirmation,uid)).fetchone()
    if not row or digest(row[1])!=row[2]:return False
    try:
        evidence=json.loads(row[1]);snapshot=json.loads(row[0])
        if not verify(evidence) or evidence['snapshot']!=snapshot:return False
        captured={m['user_id'] for m in evidence['participants']}
        actual={r[0] for r in db.execute('SELECT user_id FROM group_order_members_v1 WHERE group_id=? AND order_id=?',(group_id,order_id))}
        from backend.group_checkout import _child_id
        stored=db.execute('SELECT restaurant_id,child_order_id,subtotal_paise,snapshot FROM group_order_partitions_v1 WHERE parent_order_id=? ORDER BY restaurant_id',(order_id,)).fetchall()
        expected=sorted((p['restaurant_id'],_child_id(order_id,p['restaurant_id']),p['subtotal_paise'],canonical(p)) for p in snapshot.get('restaurant_partitions',[]))
        return captured==actual and stored==expected
    except (ValueError,TypeError,KeyError):return False


def approve(path,uid,bearer,session,group_id,checkout_id,stage,acknowledgement=None,*,now=None):
    if not isinstance(session,str) or not session or stage not in ('order','high_value'):raise groups.GroupConflict('Approval unavailable.')
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');group_proposals._actor(db,uid,bearer)
        row=db.execute('''SELECT c.selection_id,c.group_revision,c.snapshot,c.evidence,c.evidence_sha256,c.recovery_binding,
                  c.session_digest,c.bearer_digest,c.confirmation_hash,c.state,c.expires_at,c.order_id
           FROM group_fractional_checkouts_v1 c JOIN collaborative_members_v1 m ON m.group_id=c.group_id AND m.user_id=? AND m.role='HOST'
           WHERE c.group_id=? AND c.checkout_id=? AND c.host_user_id=?''',(uid,group_id,checkout_id,uid)).fetchone()
        if not row:raise groups.GroupConflict('Checkout unavailable.')
        if row[9]=='COMMITTED':
            if not _committed(db,group_id,checkout_id,row[11],uid,row[8]):raise groups.GroupConflict('Committed outcome needs reconciliation.')
            return {'status':'COMMITTED','order_id':row[11],'checkout_id':checkout_id,'replayed':True,'simulated':True}
        if (now>=row[10] or row[6]!=digest(session) or row[7]!=digest(bearer)
            or row[5]!=canonical(getattr(db,'recovery_binding',None)) or (row[9],stage) not in (('REVIEW','order'),('HIGH_VALUE','high_value'))):
            raise groups.GroupConflict('Checkout expired, changed or session unavailable.')
        current=_capture(db,uid,group_id,row[1],now=now)
        if current['selection_id']!=row[0] or canonical(current)!=row[3] or digest(row[3])!=row[4] or canonical(current['snapshot'])!=row[2]:
            raise groups.GroupConflict('The group changed. Review checkout again.')
        total=current['snapshot']['total_paise']
        if total>commerce.HIGH_VALUE_PAISE and stage=='order':
            db.execute("UPDATE group_fractional_checkouts_v1 SET state='HIGH_VALUE' WHERE checkout_id=? AND state='REVIEW'",(checkout_id,))
            return {'status':'HIGH_VALUE_APPROVAL_REQUIRED','checkout_id':checkout_id,'total_paise':total,'simulated':True}
        if stage=='high_value' and (total<=commerce.HIGH_VALUE_PAISE or type(acknowledgement) is not int or acknowledgement!=total):
            raise groups.GroupConflict('Confirm the exact high-value total.')
        from backend import group_checkout_reconstruction
        reconstruction=group_checkout_reconstruction.capture_before(db,uid,group_id,checkout_id,row[1],current,now)
        order=secrets.token_urlsafe(18)
        db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)',(order,uid,row[8],row[2],now))
        from backend.group_checkout import persist_partition
        partitions = current['snapshot'].get('restaurant_partitions',[])
        for partition in partitions:
            persist_partition(db, order, partition, independent=len(partitions)>1)
        if db.execute('UPDATE confirmations SET consumed=1 WHERE token_hash=? AND user_id=? AND consumed=0',(row[8],uid)).rowcount!=1:
            raise groups.GroupConflict('Confirmation changed.')
        db.executemany('INSERT INTO group_order_members_v1 VALUES(?,?,?)',[(order,group_id,m['user_id']) for m in current['participants']])
        event=sha256(('fractional-group-order-v1:'+order).encode()).hexdigest()
        db.execute("INSERT INTO group_order_outbox_v1 VALUES(?,?,'PENDING',?)",(event,order,now))
        if db.execute("UPDATE collaborative_groups_v1 SET state='CLOSED',revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[1])).rowcount!=1:
            raise groups.GroupConflict('Group changed.')
        if db.execute("UPDATE group_fractional_checkouts_v1 SET state='COMMITTED',order_id=? WHERE checkout_id=? AND state=?",(order,checkout_id,row[9])).rowcount!=1:
            raise groups.GroupConflict('Checkout changed.')
        group_checkout_reconstruction.capture_committed(db,uid,group_id,checkout_id,order,row[8],now,reconstruction)
        return {'status':'COMMITTED','order_id':order,'checkout_id':checkout_id,'replayed':False,'simulated':True}


def inspect(path,uid,group_id,checkout_id,*,bearer_digest=None,now=None):
    """Owner-scoped committed tracking and own unsigned historical attribution."""
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        row=db.execute('''SELECT c.order_id,c.host_user_id,c.confirmation_hash,c.evidence,o.id,o.snapshot,o.placed_at,o.cancelled_at
          FROM group_fractional_checkouts_v1 c JOIN group_order_members_v1 m ON m.order_id=c.order_id AND m.user_id=?
          JOIN orders o ON o.id=c.order_id WHERE c.group_id=? AND c.checkout_id=? AND c.state='COMMITTED' ''',(uid,group_id,checkout_id)).fetchone()
        if not row or not _committed(db,group_id,checkout_id,row[0],row[1],row[2]):raise groups.GroupConflict('Order unavailable or needs reconciliation.')
        e=json.loads(row[3]);member=next((m for m in e['participants'] if m['user_id']==uid),None)
        if member is None:raise groups.GroupConflict('Order unavailable.')
        selections=e.get('selections') if e.get('version')==2 else [e['selection']]
        own_shares=[{'selection_id':selection.get('selection_id'),'dish_id':selection['dish_id'],
                     'purchased_quantity':selection['quantity'],'weight':share['weight'],'cost_paise':share['cost_paise'],
                     'total_weight':sum(s['weight'] for s in selection['shares']),
                     'locked_by_me':any(lock.get('selection_id')==selection.get('selection_id') and lock.get('member_id')==member['member_id'] for lock in e.get('locks',[]))}
                    for selection in selections for share in selection['shares'] if share['member_id']==member['member_id']]
        prices={d['id']:d['price_paise'] for r in e['catalog'] for d in r['dishes']}
        own_items=[{'dish_id':i['dish_id'],'quantity':i['quantity'],'unit_price_paise':prices[i['dish_id']],
                    'subtotal_paise':prices[i['dish_id']]*i['quantity']} for i in member['items']]
        own_subtotal=sum(i['subtotal_paise'] for i in own_items)+sum(share['cost_paise'] for share in own_shares)
        from backend.group_checkout import tracked_status
        order=tracked_status(db,row[4:8],time.time() if now is None else now)
        return {'status':'COMMITTED','order':order,'my_items':own_items,'my_subtotal_paise':own_subtotal,
                'my_shared_share':({k:v for k,v in own_shares[0].items() if k!='selection_id'} if len(own_shares)==1 else None),
                'my_shared_shares':own_shares,
                'receipt_status':'VERIFIED_AGAINST_CAPTURED_EVIDENCE','current_validity':'NOT_CHECKED',
                'authenticity':'NOT_ESTABLISHED','simulated':True}


def status(path,uid,group_id,checkout_id,*,bearer_digest=None):
    """Read committed outcome only; absence or an in-flight request stays unknown."""
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        member=db.execute('SELECT 1 FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
        row=db.execute('SELECT state,order_id,host_user_id,confirmation_hash FROM group_fractional_checkouts_v1 WHERE group_id=? AND checkout_id=?',(group_id,checkout_id)).fetchone()
        if not member or not row or row[0]!='COMMITTED':return {'status':'UNKNOWN'}
        if not _committed(db,group_id,checkout_id,row[1],row[2],row[3]):return {'status':'UNKNOWN'}
        if not db.execute('SELECT 1 FROM group_order_members_v1 WHERE group_id=? AND order_id=? AND user_id=?',(group_id,row[1],uid)).fetchone():return {'status':'UNKNOWN'}
        return {'status':'COMMITTED','order_id':row[1],'simulated':True}


def recent(path,uid,group_id,*,bearer_digest=None):
    """List only checkout references visible to this current group member."""
    groups._id(group_id)
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        member=db.execute('SELECT role FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone()
        if not member:raise groups.GroupConflict('Group unavailable.')
        rows=db.execute('''SELECT checkout_id,state,order_id,host_user_id,confirmation_hash
            FROM group_fractional_checkouts_v1 WHERE group_id=? ORDER BY created_at DESC LIMIT 50''',(group_id,)).fetchall()
        output=[]
        for checkout,state,order,host,confirmation in rows:
            if state=='COMMITTED':
                authorized=db.execute('SELECT 1 FROM group_order_members_v1 WHERE group_id=? AND order_id=? AND user_id=?',(group_id,order,uid)).fetchone()
                if authorized or uid==host:
                    valid=bool(authorized) and _committed(db,group_id,checkout,order,host,confirmation)
                    output.append({'checkout_id':checkout,'status':'COMMITTED' if valid else 'UNKNOWN' if uid==host else 'INCONSISTENT'})
            elif uid==host:
                output.append({'checkout_id':checkout,'status':'NOT_COMMITTED' if state=='FENCED' else 'UNKNOWN'})
        return {'checkouts':output}


def resolve(path,uid,group_id,checkout_id,*,bearer_digest=None):
    """Under a write lock, recover a committed outcome or fence an absent one.

    This never dispatches placement and invalidates an outstanding approval.
    Reauthentication by the same host is allowed, subject to current authority
    and the same recovery binding; unknown evidence stays unknown.
    """
    groups._id(group_id);groups._id(checkout_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        row=db.execute('''SELECT state,order_id,host_user_id,confirmation_hash,recovery_binding
            FROM group_fractional_checkouts_v1 WHERE group_id=? AND checkout_id=?''',(group_id,checkout_id)).fetchone()
        if not row or row[2]!=uid:raise groups.GroupConflict('Checkout unavailable.')
        if row[4]!=canonical(getattr(db,'recovery_binding',None)):return {'status':'UNKNOWN'}
        if row[0]=='COMMITTED':
            return {'status':'COMMITTED','order_id':row[1]} if _committed(db,group_id,checkout_id,row[1],uid,row[3]) else {'status':'UNKNOWN'}
        existing=db.execute('SELECT id FROM orders WHERE user_id=? AND confirmation_hash=?',(uid,row[3])).fetchone()
        confirmation=db.execute('SELECT consumed FROM confirmations WHERE token_hash=? AND user_id=?',(row[3],uid)).fetchone()
        if existing or not confirmation or confirmation[0]!=0:return {'status':'UNKNOWN'}
        if row[0] in ('REVIEW','HIGH_VALUE'):
            db.execute('UPDATE confirmations SET expires_at=0 WHERE token_hash=? AND user_id=? AND consumed=0',(row[3],uid))
            if db.execute("UPDATE group_fractional_checkouts_v1 SET state='FENCED',expires_at=0 WHERE group_id=? AND checkout_id=? AND state IN ('REVIEW','HIGH_VALUE')",(group_id,checkout_id)).rowcount!=1:
                raise groups.GroupConflict('Checkout changed.')
        elif row[0]!='FENCED':return {'status':'UNKNOWN'}
        return {'status':'NOT_COMMITTED'}


def order_for_cancellation(path,uid,group_id,checkout_id,*,bearer_digest=None):
    """Return a verified committed order only to its current authenticated host."""
    groups._id(group_id);groups._id(checkout_id)
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        row=db.execute('''SELECT c.order_id,c.host_user_id,c.confirmation_hash FROM group_fractional_checkouts_v1 c
            JOIN collaborative_members_v1 m ON m.group_id=c.group_id AND m.user_id=? AND m.role='HOST'
            WHERE c.group_id=? AND c.checkout_id=? AND c.host_user_id=? AND c.state='COMMITTED' ''',(uid,group_id,checkout_id,uid)).fetchone()
        if not row or not _committed(db,group_id,checkout_id,row[0],uid,row[2]):
            raise groups.GroupConflict('Order unavailable or requires reconciliation.')
        return {'order_id':row[0]}
