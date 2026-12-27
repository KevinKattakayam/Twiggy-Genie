"""Explicit host-approved simulated group order; local SQLite effects only.

Each preview binds membership, participant requirements and selections, current
account restrictions, catalog revision and recovery epoch. Only already owned
selections are ordered. No model authority, payment or merchant dispatch occurs.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time
from backend import collaborative_groups as groups, commerce, group_allocation_verifier as verifier, group_proposals
from backend.dev_api import connect


def _canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)
def _digest(value):return sha256(value.encode()).hexdigest()


def _child_id(parent_order_id,restaurant_id):
    return sha256(_canonical(['group-simulated-child-v1',parent_order_id,restaurant_id]).encode()).hexdigest()


def persist_partition(db, order_id, partition, *, independent):
    restaurant = partition['restaurant_id']
    db.execute('INSERT INTO group_order_partitions_v1 VALUES(?,?,?,?,?)',
               (order_id, restaurant, _child_id(order_id,restaurant),
                partition['subtotal_paise'], _canonical(partition)))
    if independent:
        # All partitions share the existing cancellation window. After
        # acceptance, the simulator advances each venue from its own schedule.
        portions = sum(item['quantity'] for item in partition['items'])
        step_seconds = commerce.STEP_SECONDS + min(portions, 20) * 5
        db.execute('INSERT INTO group_restaurant_lifecycle_v1 VALUES(?,?,?)',
                   (order_id, restaurant, step_seconds))


def tracked_status(db, row, now):
    order = commerce.order_status(row, now)
    order_id, _, placed, cancelled = row
    children = []
    schedules = []
    for venue, child, subtotal, step in db.execute('''
        SELECT p.restaurant_id,p.child_order_id,p.subtotal_paise,s.step_seconds
        FROM group_order_partitions_v1 p LEFT JOIN group_restaurant_lifecycle_v1 s
          ON s.parent_order_id=p.parent_order_id AND s.restaurant_id=p.restaurant_id
        WHERE p.parent_order_id=? ORDER BY p.restaurant_id
    ''',(order_id,)):
        step = step or commerce.STEP_SECONDS
        times = [placed] + [placed + commerce.STEP_SECONDS + i * step
                            for i in range(len(commerce.STATES)-1)]
        schedules.append(times)
        timeline = _timeline(times, now, cancelled)
        children.append({'restaurant_id':venue,'order_id':child,'subtotal_paise':subtotal,
                         'state':timeline[-1]['state'],'timeline':timeline,'simulated':True})
    if schedules:
        # A group reaches a milestone when every venue has reached it.
        order['timeline'] = _timeline([max(times) for times in zip(*schedules)], now, cancelled)
        order['state'] = order['timeline'][-1]['state']
    order['restaurant_orders'] = children
    return order


def _timeline(times, now, cancelled):
    effective = cancelled if cancelled is not None else now
    timeline = [{'state':state, 'at':commerce.timestamp(at)}
                for i, (state, at) in enumerate(zip(commerce.STATES,times)) if i == 0 or at <= effective]
    if cancelled is not None:
        timeline.append({'state':'CANCELLED','at':commerce.timestamp(cancelled)})
    return timeline


def _partition_specs(items,slots,assignment):
    """Derive locally simulated partitions and participant attribution."""
    if len(slots)!=len(assignment):raise ValueError('Incomplete group attribution')
    indexed={item['dish_id']:item['restaurant_id'] for item in items}
    if len(indexed)!=len(items) or set(indexed)!=set(assignment):raise ValueError('Invalid group attribution')
    specs=[]
    for restaurant_id in sorted(set(indexed.values())):
        selected=[item for item in items if item['restaurant_id']==restaurant_id]
        attributed=[{'member_id':slot['member_id'],'dish_id':dish,'quantity':slot['quantity']}
                    for slot,dish in zip(slots,assignment) if indexed[dish]==restaurant_id]
        portions=Counter()
        for entry in attributed:portions[entry['dish_id']]+=entry['quantity']
        if portions!={item['dish_id']:item['quantity'] for item in selected}:raise ValueError('Group portions do not reconcile')
        specs.append({'restaurant_id':restaurant_id,'items':selected,'attributions':attributed,
                      'subtotal_paise':sum(item['quantity']*item['unit_price_paise'] for item in selected)})
    return specs


def _bindings(db,uid,group_id,revision):
    # Keep the full admitted deployment/database/epoch identity inside the
    # primary database, never in the customer-visible checkout response.
    return {**verifier.current_bindings(db,uid,group_id,revision),
            '_recovery_binding':getattr(db,'recovery_binding',None)}


def _current(db,uid,group_id,revision):
    group=groups._group(db,uid,group_id,revision,host=True)
    if db.execute('SELECT 1 FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone():
        raise groups.GroupConflict('A fractional shared selection needs its own checkout or explicit removal.')
    members=db.execute('SELECT user_id,member_id FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall()
    slots=[];assignment=[]
    for member_uid,member_id in members:
        items=db.execute('SELECT dish_id,quantity FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall()
        if not items:raise groups.GroupConflict('Each participant needs a reviewed selection.')
        for dish,qty in items:
            slots.append({'member_id':member_id,'quantity':qty,'candidates':[dish]});assignment.append(dish)
    if len(slots)>20 or sum(slot['quantity'] for slot in slots)>20:
        raise groups.GroupConflict('Checkout currently supports at most 20 selections and 20 portions; reduce the review to continue.')
    checked=verifier.verify_in_transaction(db,uid,group_id,revision,slots,assignment)
    if checked['status']!='VERIFIED':raise groups.GroupConflict('The shared basket needs current review.')
    catalog=commerce.catalog(db);indexed={d['id']:(r,d) for r in catalog for d in r['dishes']}
    quantities=Counter()
    for slot,dish in zip(slots,assignment):quantities[dish]+=slot['quantity']
    items=[]
    for dish_id,quantity in sorted(quantities.items()):
        restaurant,dish=indexed[dish_id]
        item={'dish_id':dish_id,'name':dish['name'],'restaurant_id':restaurant['id'],'restaurant_name':restaurant['name'],
              'quantity':quantity,'unit_price_paise':dish['price_paise'],'kind':dish['kind'],
              'jain_friendly':dish.get('jain_friendly'),'allergens':dish.get('allergens')}
        if type(dish.get('spice_level')) is int and 1<=dish['spice_level']<=5:item['spice_level']=dish['spice_level']
        if isinstance(restaurant.get('cuisine'),str):item['restaurant_cuisine']=restaurant['cuisine']
        items.append(item)
    total=sum(item['quantity']*item['unit_price_paise'] for item in items)
    if total!=checked['subtotal_paise']:raise groups.GroupConflict('The shared basket needs current review.')
    snapshot={'items':items,'total_paise':total,'subtotal_paise':total,'fees':'not modelled','simulated':True,'group_order':True}
    if groups.multiple_restaurants(db,group_id):
        partitions=_partition_specs(items,slots,assignment)
        snapshot.update({'restaurant_policy':'MULTIPLE_SIMULATED','restaurant_partitions':partitions,
                         'partition_semantics':'ATOMIC_LOCAL_PERSISTENCE_NO_MERCHANT_COMMITMENT'})
    return group,members,slots,assignment,snapshot


def preview(path,uid,bearer,session,group_id,revision,*,now=None):
    if not isinstance(session,str) or not session:raise groups.GroupConflict('Session unavailable.')
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');group_proposals._actor(db,uid,bearer)
        group,members,slots,assignment,snapshot=_current(db,uid,group_id,revision)
        bindings=_bindings(db,uid,group_id,revision)
        if db.execute("SELECT count(*) FROM group_checkouts_v1 WHERE group_id=? AND state IN ('REVIEW','HIGH_VALUE') AND expires_at>?",(group_id,now)).fetchone()[0]>=10:
            raise groups.GroupConflict('Too many active checkout reviews.')
        checkout=secrets.token_urlsafe(24);confirmation_hash=sha256(secrets.token_bytes(32)).hexdigest();expires=now+commerce.PREVIEW_TTL_SECONDS
        db.execute('INSERT INTO confirmations(token_hash,user_id,snapshot,expires_at,consumed) VALUES(?,?,?,?,0)',(confirmation_hash,uid,_canonical(snapshot),expires))
        db.execute('INSERT INTO group_checkouts_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (checkout,group_id,uid,group[1],_canonical(bindings),group_proposals._fingerprint(db,group_id),_canonical(slots),_canonical(assignment),_canonical(snapshot),confirmation_hash,_digest(session),_digest(bearer),'REVIEW',expires,None,now))
        from backend import group_decision_receipts
        evidence=group_decision_receipts.capture(db,uid,group_id,revision,slots,assignment,
            event='CHECKOUT_PREPARED',operation_ref=checkout)
        receipt=group_decision_receipts.store(db,evidence)
        return {'checkout_id':checkout,'status':'REVIEW','snapshot':snapshot,'expires_at':expires,
                'receipt_id':receipt,'high_value_approval_required':snapshot['total_paise']>commerce.HIGH_VALUE_PAISE,'simulated':True}


def _committed(db,group_id,checkout_id,order_id,host_uid,confirmation_hash):
    """Require matching order, consumed confirmation and durable outbox evidence."""
    row=db.execute('''SELECT g.slots,g.snapshot,g.assignment FROM orders o JOIN confirmations c ON c.token_hash=o.confirmation_hash
        JOIN group_order_outbox_v1 x ON x.order_id=o.id
        JOIN group_checkouts_v1 g ON g.order_id=o.id
        WHERE o.id=? AND o.user_id=? AND o.confirmation_hash=? AND c.user_id=? AND c.consumed=1
        AND c.snapshot=o.snapshot AND g.snapshot=o.snapshot AND g.checkout_id=? AND g.group_id=? AND g.state='COMMITTED' ''',
        (order_id,host_uid,confirmation_hash,host_uid,checkout_id,group_id)).fetchone()
    if not row:return False
    try:
        slots=json.loads(row[0]); slot_members={slot['member_id'] for slot in slots}
        members=db.execute('SELECT user_id,member_id FROM collaborative_members_v1 WHERE group_id=?',(group_id,)).fetchall()
        mapped={row[0] for row in db.execute('SELECT user_id FROM group_order_members_v1 WHERE group_id=? AND order_id=?',(group_id,order_id)).fetchall()}
        snapshot=json.loads(row[1]);partitions=snapshot.get('restaurant_partitions')
        stored=db.execute('SELECT restaurant_id,child_order_id,subtotal_paise,snapshot FROM group_order_partitions_v1 WHERE parent_order_id=? ORDER BY restaurant_id',(order_id,)).fetchall()
        if partitions is not None:
            if partitions!=_partition_specs(snapshot['items'],slots,json.loads(row[2])):return False
            expected=sorted((p['restaurant_id'],_child_id(order_id,p['restaurant_id']),p['subtotal_paise'],_canonical(p)) for p in partitions)
            if stored!=expected or sum(x[2] for x in stored)!=snapshot['total_paise']:return False
        elif stored:return False
        return bool(slots) and len(slot_members)==len(members) and slot_members=={member[1] for member in members} and mapped=={member[0] for member in members}
    except (TypeError,ValueError,KeyError):return False


def approve(path,uid,bearer,session,group_id,checkout_id,stage,acknowledgement=None,*,now=None):
    if not isinstance(session,str) or not session or stage not in ('order','high_value'):
        raise groups.GroupConflict('Approval unavailable.')
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');group_proposals._actor(db,uid,bearer)
        row=db.execute('''SELECT c.group_revision,c.bindings,c.account_fingerprint,c.slots,c.assignment,c.snapshot,c.confirmation_hash,
                          c.session_digest,c.bearer_digest,c.state,c.expires_at,c.order_id
             FROM group_checkouts_v1 c JOIN collaborative_members_v1 m ON m.group_id=c.group_id AND m.user_id=? AND m.role='HOST'
             WHERE c.group_id=? AND c.checkout_id=? AND c.host_user_id=?''',(uid,group_id,checkout_id,uid)).fetchone()
        if not row:raise groups.GroupConflict('Checkout unavailable.')
        if row[9]=='COMMITTED':
            if not _committed(db,group_id,checkout_id,row[11],uid,row[6]):raise groups.GroupConflict('Committed outcome needs reconciliation.')
            from backend import group_decision_receipts
            return {'status':'COMMITTED','order_id':row[11],
                    'receipt_id':group_decision_receipts.find(db,group_id,'ORDER_PLACED',checkout_id),
                    'replayed':True,'simulated':True}
        if now>=row[10] or row[7]!=_digest(session) or row[8]!=_digest(bearer):raise groups.GroupConflict('Checkout expired or session changed.')
        if (row[9],stage) not in (('REVIEW','order'),('HIGH_VALUE','high_value')):raise groups.GroupConflict('Approval stage changed.')
        try:
            group,members,slots,assignment,snapshot=_current(db,uid,group_id,row[0])
            if (_bindings(db,uid,group_id,row[0])!=json.loads(row[1]) or group_proposals._fingerprint(db,group_id)!=row[2]
                    or slots!=json.loads(row[3]) or assignment!=json.loads(row[4]) or _canonical(snapshot)!=row[5]):
                raise ValueError('Checkout stale')
        except (ValueError,TypeError,KeyError,groups.GroupConflict):raise groups.GroupConflict('The group changed. Review checkout again.') from None
        total=snapshot['total_paise']
        if total>commerce.HIGH_VALUE_PAISE and stage=='order':
            db.execute("UPDATE group_checkouts_v1 SET state='HIGH_VALUE' WHERE checkout_id=? AND state='REVIEW'",(checkout_id,))
            return {'status':'HIGH_VALUE_APPROVAL_REQUIRED','checkout_id':checkout_id,'total_paise':total,'simulated':True}
        if stage=='high_value' and (total<=commerce.HIGH_VALUE_PAISE or type(acknowledgement) is not int or acknowledgement!=total):
            raise groups.GroupConflict('Confirm the exact high-value total.')
        from backend import group_decision_receipts
        evidence=group_decision_receipts.capture(db,uid,group_id,row[0],slots,assignment,event='ORDER_PLACED',operation_ref=checkout_id,
            approvals=[{'type':'HOST_EXPLICIT_APPROVAL','high_value':total>commerce.HIGH_VALUE_PAISE}])
        order_id=secrets.token_urlsafe(18)
        db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)',(order_id,uid,row[6],row[5],now))
        partitions = snapshot.get('restaurant_partitions',[])
        for partition in partitions:
            persist_partition(db, order_id, partition, independent=len(partitions)>1)
        if db.execute('UPDATE confirmations SET consumed=1 WHERE token_hash=? AND user_id=? AND consumed=0',(row[6],uid)).rowcount!=1:
            raise groups.GroupConflict('Confirmation changed.')
        db.executemany('INSERT INTO group_order_members_v1 VALUES(?,?,?)',[(order_id,group_id,user_id) for user_id,_ in members])
        event=sha256(('group-order-v1:'+order_id).encode()).hexdigest()
        db.execute("INSERT INTO group_order_outbox_v1 VALUES(?,?,'PENDING',?)",(event,order_id,now))
        if db.execute("UPDATE collaborative_groups_v1 SET state='CLOSED',revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[0])).rowcount!=1:
            raise groups.GroupConflict('Group changed.')
        if db.execute("UPDATE group_checkouts_v1 SET state='COMMITTED',order_id=? WHERE checkout_id=? AND state=?",(order_id,checkout_id,row[9])).rowcount!=1:
            raise groups.GroupConflict('Checkout changed.')
        receipt=group_decision_receipts.store(db,evidence)
        return {'status':'COMMITTED','order_id':order_id,'receipt_id':receipt,'replayed':False,'simulated':True}


def status(path,uid,group_id,checkout_id,*,bearer_digest=None):
    """Read committed evidence only; absence never establishes noncommit."""
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        row=db.execute('''SELECT c.state,c.order_id,c.host_user_id,c.confirmation_hash FROM group_checkouts_v1 c
            JOIN collaborative_members_v1 m ON m.group_id=c.group_id AND m.user_id=?
            WHERE c.group_id=? AND c.checkout_id=?''',(uid,group_id,checkout_id)).fetchone()
        if not row or row[0]!='COMMITTED':return {'status':'UNKNOWN'}
        if not _committed(db,group_id,checkout_id,row[1],row[2],row[3]):return {'status':'UNKNOWN'}
        if not db.execute('SELECT 1 FROM group_order_members_v1 WHERE order_id=? AND user_id=?',(row[1],uid)).fetchone():return {'status':'UNKNOWN'}
        return {'status':'COMMITTED','order_id':row[1],'simulated':True}


def recent(path,uid,group_id,*,bearer_digest=None):
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        if not db.execute('SELECT 1 FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone():raise groups.GroupConflict('Group unavailable.')
        rows=db.execute('''SELECT c.checkout_id,c.order_id,c.host_user_id,c.confirmation_hash FROM group_checkouts_v1 c
            JOIN group_order_members_v1 m ON m.order_id=c.order_id AND m.user_id=?
            WHERE c.group_id=? AND c.state='COMMITTED' ORDER BY c.created_at DESC LIMIT 10''',(uid,group_id)).fetchall()
        return {'orders':[{'checkout_id':checkout,'status':'COMMITTED','order_id':order} if _committed(db,group_id,checkout,order,host,confirmation)
                          else {'checkout_id':checkout,'status':'UNKNOWN'} for checkout,order,host,confirmation in rows]}


def track(path,uid,group_id,order_id,*,now=None,bearer_digest=None):
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        row=db.execute('''SELECT o.id,o.snapshot,o.placed_at,o.cancelled_at,c.checkout_id,c.host_user_id,c.confirmation_hash FROM orders o
            JOIN group_order_members_v1 g ON g.order_id=o.id JOIN collaborative_members_v1 m ON m.group_id=g.group_id AND m.user_id=g.user_id
            JOIN group_checkouts_v1 c ON c.order_id=o.id AND c.group_id=g.group_id
            WHERE g.group_id=? AND g.user_id=? AND o.id=?''',(group_id,uid,order_id)).fetchone()
        if not row or not _committed(db,group_id,row[4],row[0],row[5],row[6]):raise groups.GroupConflict('Order unavailable or needs reconciliation.')
        return tracked_status(db,row[:4],time.time() if now is None else now)
