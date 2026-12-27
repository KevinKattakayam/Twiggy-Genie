"""Private, unsigned captured-state group evidence; never grants authority.

Every capture and its operation share a SQLite transaction. Independent
verification uses the allocation verifier and captured facts, not solver
flags. Member policy and location are not returned to any group participant.
Hashes detect inconsistencies but do not establish authenticity or signatures.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import math
import secrets
import time
from backend import allocation_verifier, catalog_revision, collaborative_groups as groups, commerce, group_allocation_verifier, request_intelligence
from backend.dev_api import connect

MAX_BYTES=4000000
_RESTAURANT=('id','city','open','latitude','longitude')
_DISH=('id','available','kind','jain_friendly','allergens','price_paise','spice_level','prep_minutes')


def _canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def _digest(value):return sha256(_canonical(value).encode()).hexdigest()


def _facts_digest(payload):
    # The optional explanation is independently derived and verified. Omitting
    # it from older receipts must not invalidate the underlying decision.
    return _digest({key: value for key, value in payload.items() if key != 'change_summary'})


def _change_summary(participants):
    """Aggregate captured before/after portions without exposing policies."""
    changed=preserved=added=removed=protected=0
    for member in participants:
        before={item['dish_id']:item['quantity'] for item in member['before']}
        if len(before)!=len(member['before']):raise ValueError('Duplicate captured selection')
        after={dish:slot['quantity'] for slot,dish in zip(member['slots'],member['assignment'])}
        if len(after)!=len(member['assignment']):raise ValueError('Duplicate captured assignment')
        changed+=int(before!=after)
        for dish in set(before)|set(after):
            old=before.get(dish,0);new=after.get(dish,0)
            preserved+=min(old,new);added+=max(0,new-old);removed+=max(0,old-new)
        protected+=sum(lock['quantity'] for lock in member['locked'] if after.get(lock['dish_id'])==lock['quantity'])
    return {'participants_changed':changed,'portions_preserved':preserved,
            'portions_added':added,'portions_removed':removed,'locked_portions_preserved':protected}


def _verify_change_summary(participants,summary):
    """Independently recompute captured change totals from per-member facts."""
    names={'participants_changed','portions_preserved','portions_added','portions_removed','locked_portions_preserved'}
    if not isinstance(summary,dict) or set(summary)!=names or any(type(summary[k]) is not int or summary[k]<0 for k in names):return False
    actual=dict.fromkeys(names,0)
    for member in participants:
        before=Counter();after=Counter()
        for item in member['before']:
            if not isinstance(item['dish_id'],str) or type(item['quantity']) is not int or item['quantity']<1 or item['dish_id'] in before:return False
            before[item['dish_id']]=item['quantity']
        if len(member['slots'])!=len(member['assignment']):return False
        for slot,dish in zip(member['slots'],member['assignment']):
            if not isinstance(dish,str) or dish in after or type(slot['quantity']) is not int or slot['quantity']<1:return False
            after[dish]=slot['quantity']
        actual['participants_changed']+=int(before!=after)
        actual['portions_preserved']+=sum((before&after).values())
        actual['portions_added']+=sum((after-before).values())
        actual['portions_removed']+=sum((before-after).values())
        for lock in member['locked']:
            if after.get(lock['dish_id'])==lock['quantity']:actual['locked_portions_preserved']+=lock['quantity']
    return actual==summary


def capture(db,uid,group_id,revision,slots,assignment,*,event,operation_ref,approvals=None):
    """Construct bounded private evidence while the caller holds its write lock."""
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    if not db.in_transaction or event not in ('PROPOSAL_APPLIED','ORDER_PLACED','CHECKOUT_PREPARED'):
        raise groups.GroupConflict('Group evidence unavailable.')
    check=group_allocation_verifier.verify_in_transaction(db,uid,group_id,revision,slots,assignment)
    if check['status']!='VERIFIED':raise groups.GroupConflict('Group evidence cannot be verified.')
    group=groups._group(db,uid,group_id,revision,host=True)
    binding=group_allocation_verifier.current_bindings(db,uid,group_id,revision)
    all_catalog=commerce.catalog(db);selected=set(assignment);catalog=[]
    counts=Counter(d['id'] for r in all_catalog for d in r['dishes'])
    if any(counts.get(d)!=1 for d in selected):raise groups.GroupConflict('Group evidence is ambiguous.')
    for restaurant in all_catalog:
        dishes=[{k:d[k] for k in _DISH if k in d} for d in restaurant['dishes'] if d['id'] in selected]
        if dishes:catalog.append({**{k:restaurant[k] for k in _RESTAURANT if k in restaurant},'dishes':dishes})
    participants=[]
    for member_uid,member_id,budget in db.execute('SELECT user_id,member_id,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
        pairs=[(s,d) for s,d in zip(slots,assignment) if s['member_id']==member_id]
        user=commerce.profile(db,member_uid);conf=commerce.settings(db,member_uid)
        if budget is not None:conf['budget_paise']=min(budget,conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100)
        requirements=groups._requirements(db,member_uid,group_id)
        expected_quantity=None
        if requirements['revision']:
            state,_=groups._validated_requirements(requirements['values'],requirements['revision'])
            effective=request_intelligence.compose(user,conf,state)
            if effective['status']!='READY':raise groups.GroupConflict('Group evidence needs review.')
            expected_quantity=effective['quantity']
            levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
            if effective['diet_requirements']:conf['request_diet']=max(effective['diet_requirements'],key=lambda x:levels[x])
            conf['request_allergens']=effective['allergens']
            for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):
                conf[field]=effective[field]
        # Coordinates are needed only when an explicit time constraint must be rechecked.
        safe_user={k:user.get(k) for k in ('diet','allergens','budget','city')}
        safe_user.update({k:user.get(k) if conf.get('max_eta_minutes') is not None else None for k in ('latitude','longitude')})
        before=[{'dish_id':dish,'quantity':quantity,'locked':bool(locked)} for dish,quantity,locked in db.execute(
            'SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member_uid)).fetchall()]
        locks=[{'dish_id':item['dish_id'],'quantity':item['quantity']} for item in before if item['locked']]
        participants.append({'member_id':member_id,'user_id':member_uid,'policy':safe_user,'constraints':conf,
          'slots':[{'quantity':s['quantity'],'requirements':{}} for s,_ in pairs],
          'assignment':[d for _,d in pairs],'before':before,'locked':locks,'expected_quantity':expected_quantity})
    from backend import group_proposals
    payload={'version':1,'event':event,'group_id':group_id,'operation_ref':operation_ref,
             'operation_binding_version':1,
             'group_revision':revision,'bindings':binding,'shared_budget_paise':group[2],
             'allow_multiple_restaurants':groups.multiple_restaurants(db,group_id),
             'account_fingerprint':group_proposals._fingerprint(db,group_id),
             'participants':participants,'catalog':catalog,'subtotal_paise':check['subtotal_paise'],
             'approval_references':approvals or [],'solver_status':'NOT_CAPTURED',
             'authorization':'NOT_GRANTED','authenticity':'NOT_ESTABLISHED',
             'evidence_scope':'CAPTURED_SELECTED_FACTS_ONLY','created_at':time.time()}
    if event=='PROPOSAL_APPLIED':payload['change_summary']=_change_summary(participants)
    if _verify(payload)!='VERIFIED':raise groups.GroupConflict('Group evidence failed independent verification.')
    return payload


def _verify(payload):
    """Recompute participant and shared constraints from captured facts."""
    try:
        if payload['version']!=1 or payload['event'] not in ('PROPOSAL_APPLIED','ORDER_PLACED','CHECKOUT_PREPARED'):
            return 'UNSUPPORTED'
        members=payload['participants'];catalog=payload['catalog']
        if 'change_summary' in payload and (payload['event']!='PROPOSAL_APPLIED' or not _verify_change_summary(members,payload['change_summary'])):
            return 'INVALID'
        multiple=payload.get('allow_multiple_restaurants',False)
        if type(multiple) is not bool:return 'INVALID'
        if not isinstance(members,list) or not 1<=len(members)<=20:return 'INVALID'
        if len({m['member_id'] for m in members})!=len(members):return 'INVALID'
        if any(type(m['user_id']) is not int for m in members) or len({m['user_id'] for m in members})!=len(members):return 'INVALID'
        bindings = payload['bindings']
        bindings_by_member = {row['member_id']: row for row in bindings['members']}
        if (bindings['group_revision'] != payload['group_revision']
                or len(bindings_by_member) != len(bindings['members'])
                or set(bindings_by_member) != {member['member_id'] for member in members}
                or payload['authorization'] != 'NOT_GRANTED' or payload['authenticity'] != 'NOT_ESTABLISHED'):
            return 'INVALID'
        if sum(sum(s['quantity'] for s in m['slots']) for m in members)>20:return 'INVALID'
        prices=Counter(d['id'] for r in catalog for d in r['dishes']);total=0;restaurant_ids=set()
        restaurants={d['id']:r['id'] for r in catalog for d in r['dishes']}
        for m in members:
            if m['constraints']['version'] != bindings_by_member[m['member_id']]['cart_revision']:return 'INVALID'
            choices=m['assignment'];slots=m['slots']
            if len(choices)!=len(slots) or not choices or len(set(choices))!=len(choices):return 'INVALID'
            if any(prices.get(d)!=1 for d in choices):return 'INVALID'
            restaurant_ids.update(restaurants[d] for d in choices)
            chosen={d:s['quantity'] for s,d in zip(slots,choices)}
            if sorted((x['dish_id'],x['quantity']) for x in m['locked'])!=sorted((x['dish_id'],x['quantity']) for x in m['before'] if x['locked']):return 'INVALID'
            if any(chosen.get(lock['dish_id'])!=lock['quantity'] for lock in m['locked']):return 'INVALID'
            if m['expected_quantity'] is not None and sum(chosen.values())!=m['expected_quantity']:return 'INVALID'
            result=allocation_verifier.verify(m['policy'],m['constraints'],catalog,slots,choices,allow_multiple_restaurants=multiple)
            if result['status']!='VERIFIED' or type(result['subtotal_paise']) is not int:return 'INVALID'
            total+=result['subtotal_paise']
        if (not multiple and len(restaurant_ids)!=1) or not restaurant_ids or total!=payload['subtotal_paise']:return 'INVALID'
        if payload['shared_budget_paise'] is not None and total>payload['shared_budget_paise']:return 'INVALID'
        approvals=payload['approval_references']
        if not isinstance(approvals,list):return 'INVALID'
        if payload['event'] in ('ORDER_PLACED','CHECKOUT_PREPARED'):
            expected_approvals=[{'type':'HOST_EXPLICIT_APPROVAL','high_value':total>commerce.HIGH_VALUE_PAISE}] if payload['event']=='ORDER_PLACED' else []
            if approvals!=expected_approvals:return 'INVALID'
            if any(sorted((i['dish_id'],i['quantity']) for i in m['before'])!=sorted(zip(m['assignment'],(s['quantity'] for s in m['slots']))) for m in members):return 'INVALID'
        else:
            known={m['member_id'] for m in members}
            if not approvals or any(set(a)!={'member_id','user_id','selection_revision'} or a['member_id'] not in known
                                    or type(a['user_id']) is not int or type(a['selection_revision']) is not int for a in approvals):return 'INVALID'
            if len({a['member_id'] for a in approvals})!=len(approvals) or len({a['user_id'] for a in approvals})!=len(approvals):return 'INVALID'
            prior={b['member_id']:b for b in payload['bindings']['members']}
            required={(m['member_id'],m['user_id'],prior[m['member_id']]['selection_revision']) for m in members
                      if sorted((i['dish_id'],i['quantity']) for i in m['before'])!=sorted(zip(m['assignment'],(s['quantity'] for s in m['slots'])))}
            if required!={(a['member_id'],a['user_id'],a['selection_revision']) for a in approvals}:return 'INVALID'
        return 'VERIFIED'
    except (KeyError,TypeError,ValueError,OverflowError):return 'INVALID'


def store(db,payload):
    """Persist in the existing operation transaction; do not expose private facts."""
    if not db.in_transaction or _verify(payload)!='VERIFIED':raise groups.GroupConflict('Group evidence unavailable.')
    if db.execute('SELECT 1 FROM group_receipt_retirements_v1 WHERE group_id=? AND event_type=? AND operation_ref=?',
                  (payload['group_id'],payload['event'],payload['operation_ref'])).fetchone():
        raise groups.GroupConflict('Group evidence was retired.')
    raw=_canonical(payload)
    if len(raw.encode())>MAX_BYTES:raise groups.GroupConflict('Group evidence is too large.')
    review=payload['event']=='CHECKOUT_PREPARED'
    table='group_checkout_review_receipts_v1' if review else 'group_decision_receipts_v1'
    members_table='group_checkout_review_receipt_members_v1' if review else 'group_receipt_members_v1'
    prior=db.execute(f'SELECT receipt_id,payload_sha256 FROM {table} WHERE group_id=? AND event_type=? AND operation_ref=?',
                     (payload['group_id'],payload['event'],payload['operation_ref'])).fetchone()
    if prior:
        if prior[1]!=_digest(payload):raise groups.GroupConflict('Group evidence conflicts with an existing operation.')
        return prior[0]
    rid=secrets.token_urlsafe(24)
    db.execute(f'INSERT INTO {table} VALUES(?,?,?,?,?,?,?)',
               (rid,payload['group_id'],payload['event'],payload['operation_ref'],raw,_digest(payload),payload['created_at']))
    db.executemany(f'INSERT INTO {members_table} VALUES(?,?,?)',
                   [(rid,m['user_id'],m['member_id']) for m in payload['participants']])
    db.execute('INSERT INTO group_receipt_operation_bindings_v1 VALUES(?,?,?,?,?)',
               (payload['group_id'], payload['event'], payload['operation_ref'], rid, _facts_digest(payload)))
    return rid


def _member(db,uid,group_id):
    groups._id(group_id)
    if not db.execute('SELECT 1 FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone():
        raise groups.GroupConflict('Group evidence unavailable.')


def _authorize(db,uid,bearer,group_id):
    from backend import approval_workflow_fences
    if not isinstance(bearer,str) or not bearer or not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()):
        raise groups.GroupConflict('Group evidence unavailable.')
    _member(db,uid,group_id)


def list_receipts(path,uid,bearer,group_id):
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');_authorize(db,uid,bearer,group_id)
        rows=db.execute('''SELECT receipt_id,event_type,created_at FROM (
          SELECT receipt_id,event_type,created_at FROM group_decision_receipts_v1 WHERE group_id=?
          UNION ALL SELECT receipt_id,event_type,created_at FROM group_checkout_review_receipts_v1 WHERE group_id=?
          ) ORDER BY created_at DESC LIMIT 50''',(group_id,group_id)).fetchall()
        return {'receipts':[{'receipt_id':r[0],'event':r[1],'created_at':r[2]} for r in rows]}


def find(db,group_id,event,operation_ref):
    table='group_checkout_review_receipts_v1' if event=='CHECKOUT_PREPARED' else 'group_decision_receipts_v1'
    row=db.execute(f'SELECT receipt_id FROM {table} WHERE group_id=? AND event_type=? AND operation_ref=?',
                   (group_id,event,operation_ref)).fetchone()
    return row[0] if row else None


def _captured_assignment(payload):
    return sorted((m['member_id'],s['quantity'],dish) for m in payload['participants']
                  for s,dish in zip(m['slots'],m['assignment']))


def _operation_link(db,payload,receipt_id):
    """Match private captured facts to the authoritative committed operation."""
    try:
        group_id=payload['group_id'];ref=payload['operation_ref'];event=payload['event']
        member_table='group_checkout_review_receipt_members_v1' if event=='CHECKOUT_PREPARED' else 'group_receipt_members_v1'
        membership={(r[0],r[1]) for r in db.execute(f'SELECT user_id,member_id FROM {member_table} WHERE receipt_id=?',(receipt_id,)).fetchall()}
        if membership!={(m['user_id'],m['member_id']) for m in payload['participants']}:return False
        if event=='PROPOSAL_APPLIED':
            row=db.execute("""SELECT slots,assignment,bindings,group_revision,account_fingerprint,request_hash,result_revision
                              FROM group_proposals_v1 WHERE group_id=? AND proposal_id=? AND state='COMMITTED'""",(group_id,ref)).fetchone()
            if not row:return False
            slots=json.loads(row[0]);assignment=json.loads(row[1]);bindings=json.loads(row[2])
            from backend import group_proposals
            request_hash = sha256(group_proposals._canonical({'slots': slots, 'assignment': assignment, 'bindings': bindings}).encode()).hexdigest()
            if (len(slots)!=len(assignment) or row[3]!=payload['group_revision'] or bindings!=payload['bindings']
                    or row[4]!=payload['account_fingerprint'] or row[5]!=request_hash or row[6]!=row[3]+1):return False
            if sorted((slot['member_id'],slot['quantity'],dish) for slot,dish in zip(slots,assignment))!=_captured_assignment(payload):return False
            for approval in payload['approval_references']:
                found=db.execute('SELECT selection_revision FROM group_proposal_approvals_v1 WHERE proposal_id=? AND user_id=?',(ref,approval['user_id'])).fetchone()
                if found!=(approval['selection_revision'],):return False
            return True
        from backend import group_checkout
        row=db.execute("""SELECT order_id,host_user_id,confirmation_hash,slots,assignment,bindings,group_revision,snapshot,account_fingerprint,state
                           FROM group_checkouts_v1 WHERE group_id=? AND checkout_id=?""",(group_id,ref)).fetchone()
        if not row:return False
        if event=='ORDER_PLACED' and not group_checkout._committed(db,group_id,ref,*row[:3]):return False
        if db.execute('SELECT snapshot,consumed FROM confirmations WHERE token_hash=? AND user_id=?',
                      (row[2], row[1])).fetchone() != (row[7], int(row[9] == 'COMMITTED')):return False
        slots=json.loads(row[3]);assignment=json.loads(row[4]);bindings=json.loads(row[5]);snapshot=json.loads(row[7])
        bindings.pop('_recovery_binding',None)
        if (len(slots)!=len(assignment) or row[6]!=payload['group_revision'] or bindings!=payload['bindings']
                or row[8]!=payload['account_fingerprint']):return False
        if sorted((slot['member_id'],slot['quantity'],dish) for slot,dish in zip(slots,assignment))!=_captured_assignment(payload):return False
        quantities=Counter()
        for _,quantity,dish in _captured_assignment(payload):quantities[dish]+=quantity
        items=snapshot['items']
        if len(items)!=len(quantities) or {item['dish_id']:item['quantity'] for item in items}!=dict(quantities):return False
        if payload.get('allow_multiple_restaurants',False):
            if (snapshot.get('restaurant_policy')!='MULTIPLE_SIMULATED' or
                snapshot.get('restaurant_partitions')!=group_checkout._partition_specs(items,slots,assignment)):return False
        elif snapshot.get('restaurant_partitions') is not None:return False
        facts = {dish['id']: (restaurant['id'], dish['price_paise'], dish['kind'], dish.get('allergens'))
                 for restaurant in payload['catalog'] for dish in restaurant['dishes']}
        if any((item['restaurant_id'], item['unit_price_paise'], item['kind'], item.get('allergens'))
               != facts.get(item['dish_id']) for item in items):return False
        return snapshot['total_paise']==snapshot['subtotal_paise']==payload['subtotal_paise']
    except (KeyError,TypeError,ValueError,OverflowError,json.JSONDecodeError):return False


def inspect(path,uid,bearer,group_id,receipt_id):
    """Return the aggregate and the caller's own verified attribution."""
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');_authorize(db,uid,bearer,group_id)
        row=db.execute('''SELECT event_type,operation_ref,payload,payload_sha256 FROM group_decision_receipts_v1 WHERE group_id=? AND receipt_id=?
          UNION ALL SELECT event_type,operation_ref,payload,payload_sha256 FROM group_checkout_review_receipts_v1 WHERE group_id=? AND receipt_id=?''',
          (group_id,receipt_id,group_id,receipt_id)).fetchone()
        if not row:raise groups.GroupConflict('Group evidence unavailable.')
        try:
            if len(row[2].encode())>MAX_BYTES:raise ValueError()
            payload=json.loads(row[2])
            if _digest(payload)!=row[3] or payload['event']!=row[0] or payload['operation_ref']!=row[1] or payload['group_id']!=group_id:raise ValueError()
            valid=_verify(payload)
        except (ValueError,TypeError,KeyError,json.JSONDecodeError):return {'status':'INCONSISTENT_EVIDENCE','authorization':'NOT_GRANTED'}
        if valid!='VERIFIED':return {'status':'INCONSISTENT_EVIDENCE','authorization':'NOT_GRANTED'}
        anchor = db.execute("""SELECT receipt_id,facts_sha256 FROM group_receipt_operation_bindings_v1
                              WHERE group_id=? AND event_type=? AND operation_ref=?""",
                            (group_id, row[0], row[1])).fetchone()
        if ((anchor is not None or 'operation_binding_version' in payload)
                and (payload.get('operation_binding_version') != 1 or anchor != (receipt_id, _facts_digest(payload)))):
            return {'status':'INCONSISTENT_EVIDENCE','authorization':'NOT_GRANTED'}
        linked=_operation_link(db,payload,receipt_id)
        personal={}
        if linked and payload['event']=='ORDER_PLACED':
            # Only the requesting captured participant's own attribution is
            # exposed. Prices and quantities come from verified evidence, not
            # the current catalog or other participants' private data.
            participant=next((m for m in payload['participants'] if m['user_id']==uid),None)
            if participant is None:return {'status':'INCONSISTENT_EVIDENCE','authorization':'NOT_GRANTED'}
            prices={d['id']:d['price_paise'] for restaurant in payload['catalog'] for d in restaurant['dishes']}
            own=[{'dish_id':dish,'quantity':slot['quantity'],'unit_price_paise':prices[dish],
                  'subtotal_paise':slot['quantity']*prices[dish]}
                 for slot,dish in zip(participant['slots'],participant['assignment'])]
            personal={'my_items':own,'my_subtotal_paise':sum(item['subtotal_paise'] for item in own)}
        return {'receipt_id':receipt_id,'event':row[0],
                'status':'VERIFIED_AGAINST_CAPTURED_EVIDENCE' if linked else 'OPERATION_EVIDENCE_MISSING',
                'subtotal_paise':payload['subtotal_paise'],'participant_count':len(payload['participants']),
                'catalog_revision':payload['bindings']['catalog_revision'],
                'operation_binding': ('MATCHED' if anchor else 'LEGACY_OPERATION_LINK') if linked else 'UNAVAILABLE',
                'menu_revision_freshness': ('CURRENT' if catalog_revision.current(db) == payload['bindings']['catalog_revision']
                                      else 'HISTORICAL_OR_UNAVAILABLE') if linked else 'NOT_CHECKED',
                'historical_scope':'SELECTED_FACTS_ONLY','current_state':'NOT_CHECKED',
                'authenticity':'NOT_ESTABLISHED','authorization':'NOT_GRANTED',
                **personal,
                **({'change_summary':payload['change_summary']} if linked and 'change_summary' in payload else {})}


def _retire(db, row, reason, requested_by, now):
    """Remove private captured facts and retain only an operation retirement marker."""
    rid,group_id,event,ref=row
    db.execute('INSERT INTO group_receipt_retirements_v1 VALUES(?,?,?,?,?,?,?)',
               (rid,group_id,event,ref,now,reason,requested_by))
    members='group_checkout_review_receipt_members_v1' if event=='CHECKOUT_PREPARED' else 'group_receipt_members_v1'
    table='group_checkout_review_receipts_v1' if event=='CHECKOUT_PREPARED' else 'group_decision_receipts_v1'
    db.execute(f'DELETE FROM {members} WHERE receipt_id=?',(rid,))
    db.execute('DELETE FROM group_receipt_operation_bindings_v1 WHERE receipt_id=?', (rid,))
    db.execute(f'DELETE FROM {table} WHERE receipt_id=?',(rid,))


def erase(path,uid,bearer,group_id,receipt_id):
    """A captured participant may remove shared evidence, including after leaving.

    This removes the whole shared receipt for every participant; it does not
    erase copies in backups or alter any order, approval, or operation result.
    """
    from backend import approval_workflow_fences
    groups._id(group_id)
    with closing(connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        if not isinstance(bearer,str) or not bearer or not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()):
            raise groups.GroupConflict('Group evidence unavailable.')
        row=db.execute('''SELECT r.receipt_id,r.group_id,r.event_type,r.operation_ref FROM group_decision_receipts_v1 r
          JOIN group_receipt_members_v1 m ON m.receipt_id=r.receipt_id WHERE r.group_id=? AND r.receipt_id=? AND m.user_id=?
          UNION ALL SELECT r.receipt_id,r.group_id,r.event_type,r.operation_ref FROM group_checkout_review_receipts_v1 r
          JOIN group_checkout_review_receipt_members_v1 m ON m.receipt_id=r.receipt_id WHERE r.group_id=? AND r.receipt_id=? AND m.user_id=?''',
          (group_id,receipt_id,uid,group_id,receipt_id,uid)).fetchone()
        if row:
            _retire(db,row,'PARTICIPANT_REQUEST',uid,time.time())
            db.commit()
            return {'status':'REMOVED','order_changed':False}
        prior=db.execute("SELECT 1 FROM group_receipt_retirements_v1 WHERE group_id=? AND receipt_id=? AND requested_by=? AND reason='PARTICIPANT_REQUEST'",
                         (group_id,receipt_id,uid)).fetchone()
        if prior:
            db.commit()
            return {'status':'ALREADY_REMOVED','order_changed':False}
        raise groups.GroupConflict('Group evidence unavailable.')


def purge_expired(path, *, retention_seconds, now=None, limit=50):
    """Trusted local operator action; no automatic retention period is assumed.

    Bounded transactions avoid deleting historical evidence without a configured
    policy. Independent backups require their own retention and erasure process.
    """
    if type(retention_seconds) is not int or not 86400<=retention_seconds<=315576000:
        raise ValueError('retention_seconds must be between one day and ten years')
    if type(limit) is not int or not 1<=limit<=100:
        raise ValueError('limit must be between 1 and 100')
    if now is None:now=time.time()
    if isinstance(now,bool) or not isinstance(now,(int,float)) or not math.isfinite(now) or now<0:
        raise ValueError('invalid current time')
    with closing(connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute('''SELECT receipt_id,group_id,event_type,operation_ref FROM (
          SELECT receipt_id,group_id,event_type,operation_ref,created_at FROM group_decision_receipts_v1 WHERE created_at<=?
          UNION ALL SELECT receipt_id,group_id,event_type,operation_ref,created_at FROM group_checkout_review_receipts_v1 WHERE created_at<=?
          ) ORDER BY created_at,receipt_id LIMIT ?''',(now-retention_seconds,now-retention_seconds,limit+1)).fetchall()
        for row in rows[:limit]:_retire(db,row,'RETENTION_EXPIRED',None,now)
        db.commit()
        return {'retired':min(len(rows),limit),'has_more':len(rows)>limit}
