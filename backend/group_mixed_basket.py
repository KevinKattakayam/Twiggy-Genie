"""One reviewed, atomic personal-and-shared basket change; never checkout authority.

The host supplies complete desired personal and shared selections. All current
members approve the exact bound proposal. Candidate validation uses a rollback
savepoint and the existing shared quote and independent checkout verifier. No
candidate mutation can escape that savepoint.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time

from backend import collaborative_groups as groups, commerce, group_allocation_verifier, group_proposals
from backend import group_shared_basket as basket, group_shared_dishes as shared
from backend.dev_api import connect

SCHEMA = 'MIXED_BASKET_V33'
TTL = shared.SHARED_REVIEW_TTL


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


def _shared_items(previous, requested):
    if not previous:raise groups.GroupConflict('An active shared basket is required.')
    try:
        saved=json.loads(previous[1]); old=saved['items'] if saved.get('schema')==basket.SCHEMA else [{**saved,'selection_id':previous[0]}]
        old_ids={item['selection_id'] for item in old}
    except (KeyError,TypeError,ValueError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
    if not isinstance(requested,list) or not 1<=len(requested)<=20:raise groups.GroupConflict('Invalid shared selections.')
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
        result=basket._compute(db,host,group_id,revision,items)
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


def _payload(db,host,group_id,revision,personal,items):
    groups._group(db,host,group_id,revision,host=True)
    members=_members(db,group_id);before=_personal(db,group_id,members);after=_desired(before,personal)
    previous=basket._active(db,group_id);items=_shared_items(previous,items)
    candidate=_candidate(db,host,group_id,revision,before,after,items,previous)
    try: old=json.loads(previous[1]);old_items=old['items'] if old.get('schema')==basket.SCHEMA else [{**old,'selection_id':previous[0]}]
    except (ValueError,KeyError,TypeError):raise groups.GroupConflict('Existing basket needs reconciliation.') from None
    if before==after and basket._request_items(old_items)==basket._request_items(candidate['items']):raise groups.GroupConflict('No changes to review.')
    return {'schema':SCHEMA,'host_user_id':host,'group_id':group_id,'group_revision':revision,
            'bindings':group_allocation_verifier.current_bindings(db,host,group_id,revision),
            'account_fingerprint':group_proposals._fingerprint(db,group_id),
            'previous':{'selection_id':previous[0],'digest':sha256(previous[1].encode()).hexdigest()},
            'before_personal':before,'after_personal':after,'before_shared':old_items,'candidate':candidate}


def propose(path,uid,group_id,revision,personal,items,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest)
        payload=_payload(db,uid,group_id,revision,personal,items)
        if db.execute("SELECT count(*) FROM group_mixed_reviews_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:
            raise groups.GroupConflict('Too many pending mixed reviews.')
        review=secrets.token_urlsafe(24);checksum=basket.digest(payload)
        db.execute('INSERT INTO group_mixed_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (review,group_id,uid,revision,basket.canonical(payload),checksum,'PREPARED',None,None,stamp+TTL,stamp))
        return {'review_id':review,'status':'PREPARED','total_paise':payload['candidate']['total_paise'],'checkout_authorization':'NOT_GRANTED'}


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
        current=_payload(db,row[0],group_id,row[1],request,basket._request_items(payload['candidate']['items']))
        if current!=payload:raise ValueError()
        return member,row,payload
    except (KeyError,TypeError,ValueError,groups.GroupConflict):raise groups.GroupConflict('Mixed review is stale or unavailable.') from None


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
        approved={x[0] for x in db.execute('SELECT member_id FROM group_mixed_approvals_v1 WHERE review_id=?',(review_id,)).fetchall()}
        return {'status':'PREPARED','review_id':review_id,'before_personal':before['items'],'after_personal':after['items'],
                'personal_changes':[{'member_id':old['member_id'],'mine':old['member_id']==member[1],
                    'before_items':old['items'],'after_items':new['items']} for old,new in zip(payload['before_personal'],payload['after_personal'])],
                'before_shared':old_shared,'after_shared':new_shared,
                'my_before_paise':own_total(old_personal_total,old_shared),'my_after_paise':own_total(new_personal_total,new_shared),
                'before_price_basis':'CURRENT_LISTED_PERSONAL_AND_PREVIOUS_SHARED',
                'total_paise':payload['candidate']['total_paise'],'approval_required':member[1] not in approved,
                'all_approved':len(approved)==len(payload['before_personal']),'checkout_authorization':'NOT_GRANTED'}


def approve(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);member,row,payload=_review(db,uid,group_id,review_id,stamp)
        if payload is None:raise groups.GroupConflict('Mixed review is no longer pending.')
        db.execute('INSERT OR IGNORE INTO group_mixed_approvals_v1 VALUES(?,?,?,?,?,?)',(review_id,member[1],uid,member[2],row[3],stamp))
        return {'status':'APPROVED','checkout_authorization':'NOT_GRANTED'}


def revoke_approval(path,uid,group_id,review_id,*,bearer_digest=None,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);_,_,payload=_review(db,uid,group_id,review_id,stamp)
        if payload is None:raise groups.GroupConflict('Mixed review is no longer pending.')
        db.execute('DELETE FROM group_mixed_approvals_v1 WHERE review_id=? AND user_id=?',(review_id,uid))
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
        approved=db.execute('SELECT member_id,user_id,selection_revision,payload_sha256 FROM group_mixed_approvals_v1 WHERE review_id=?',(review_id,)).fetchall()
        wanted={(x['member_id'],x['user_id'],x['selection_revision'],row[3]) for x in payload['before_personal']}
        if set(approved)!=wanted:raise groups.GroupConflict('Every participant must approve the exact mixed basket.')
        _change_personal(db,group_id,payload['before_personal'],payload['after_personal'])
        candidate=basket._compute(db,uid,group_id,row[1],basket._request_items(payload['candidate']['items']))
        if candidate!=payload['candidate']:raise groups.GroupConflict('Candidate changed. Review again.')
        old=basket._active(db,group_id)
        if not old or old[0]!=payload['previous']['selection_id'] or sha256(old[1].encode()).hexdigest()!=payload['previous']['digest']:
            raise groups.GroupConflict('Basket changed. Review again.')
        standard={'schema':basket.SCHEMA,'basket':candidate,'previous':payload['previous'],
                  'mixed_source':{'review_id':review_id,'payload_sha256':row[3]}}
        standard_id=secrets.token_urlsafe(24);checksum=basket.digest(standard)
        db.execute('INSERT INTO group_shared_reviews_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                   (standard_id,group_id,uid,row[1],checksum,basket.canonical(standard),'PREPARED',row[7],stamp))
        # Preserve evidence of the actual mixed approvals separately. This
        # derived review represents precisely the same verified resulting facts.
        for user_id,member_id,revision in _members(db,group_id):
            db.execute('INSERT INTO group_shared_review_approvals_v1 VALUES(?,?,?,?,?)',(standard_id,member_id,user_id,revision,stamp))
        db.execute('UPDATE group_fractional_selections_v1 SET active=0 WHERE selection_id=? AND group_id=? AND active=1',(old[0],group_id))
        if db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,row[1])).rowcount!=1:
            raise groups.GroupConflict('Group changed.')
        newrev=row[1]+1;computed=basket._compute(db,uid,group_id,newrev,basket._request_items(candidate['items']))
        if any(computed.get(k)!=candidate.get(k) for k in ('items','personal_items','personal_subtotal_paise','total_paise','locks')):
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
        standard=db.execute('SELECT quote_json FROM group_shared_reviews_v1 WHERE group_id=? AND review_id=?',(group_id,review_id)).fetchone()
        if not standard:return False
        marker=json.loads(standard[0]).get('mixed_source')
        row=db.execute('SELECT review_id,payload,payload_sha256,state,result_revision FROM group_mixed_reviews_v1 WHERE group_id=? AND basket_id=?',(group_id,basket_id)).fetchone()
        if marker is None:return row is None
        if (not isinstance(marker,dict) or set(marker)!={'review_id','payload_sha256'} or not row or
            marker!={'review_id':row[0],'payload_sha256':row[2]}):return False
        payload=json.loads(row[1]);before=payload['before_personal'];after=payload['after_personal']
        if (payload['schema']!=SCHEMA or payload['group_id']!=group_id or basket.digest(payload)!=row[2] or row[3]!='COMMITTED'
            or row[4]!=payload['group_revision']+1 or len(before)!=len(after)):
            return False
        if any(payload['candidate'].get(key)!=quote.get(key) for key in ('items','personal_items','personal_subtotal_paise','total_paise','locks')):return False
        expected={(entry['member_id'],entry['user_id'],entry['selection_revision'],row[2]) for entry in before}
        actual=set(db.execute('SELECT member_id,user_id,selection_revision,payload_sha256 FROM group_mixed_approvals_v1 WHERE review_id=?',(row[0],)).fetchall())
        if actual!=expected:return False
        if any(old['member_id']!=new['member_id'] or old['user_id']!=new['user_id'] or old['selection_revision']!=new['selection_revision'] for old,new in zip(before,after)):return False
        expected_derived={(old['member_id'],old['user_id'],old['selection_revision']+(old['items']!=new['items'])) for old,new in zip(before,after)}
        actual_derived=set(db.execute('SELECT member_id,user_id,selection_revision FROM group_shared_review_approvals_v1 WHERE review_id=?',(review_id,)).fetchall())
        return expected_derived==actual_derived
    except (AttributeError,ValueError,KeyError,TypeError,groups.GroupConflict):return False
