"""Reviewed group selection changes; never authorizes checkout.

Each affected member must explicitly approve. Changes, revision increment and
committed operation outcome are atomic in the primary SQLite database. External
provider and independent disaster-recovery guarantees are not implied.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time
from backend import approval_workflow_fences, collaborative_groups as groups, commerce, group_allocation_verifier as verifier
from backend.dev_api import connect

TTL=600

def _canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)

def _actor(db,uid,bearer):
    if not isinstance(bearer,str) or not bearer or not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()):
        raise groups.GroupConflict('Session unavailable.')

def _fingerprint(db,group_id):
    records=[]
    for uid,member_id in db.execute('SELECT user_id,member_id FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
        profile=commerce.profile(db,uid)
        records.append([member_id,{key:profile.get(key) for key in ('diet','allergens','budget','city','latitude','longitude')}])
    return sha256(_canonical({'members':records,'recovery_binding':getattr(db,'recovery_binding',None)}).encode()).hexdigest()

def _state(db,uid,group_id,proposal_id,*,host=False,now=None):
    groups._id(group_id)
    membership=db.execute('SELECT g.state,m.role FROM collaborative_groups_v1 g JOIN collaborative_members_v1 m ON m.group_id=g.group_id WHERE g.group_id=? AND m.user_id=?',(group_id,uid)).fetchone()
    if not membership or (host and membership[1]!='HOST'):raise groups.GroupConflict('Proposal unavailable.')
    row=db.execute('SELECT host_user_id,group_revision,bindings,account_fingerprint,slots,assignment,request_hash,state,result_revision,expires_at FROM group_proposals_v1 WHERE group_id=? AND proposal_id=?',(group_id,proposal_id)).fetchone()
    if not row:raise groups.GroupConflict('Proposal unavailable.')
    if row[7]!='COMMITTED' and (membership[0]!='ACTIVE' or (time.time() if now is None else now)>=row[9]):raise groups.GroupConflict('Proposal expired or group closed.')
    return row

def _validate(db,uid,group_id,row):
    host,revision,bindings,fingerprint,slots,assignment,digest,_,_,_=row
    try:
        bindings=json.loads(bindings);slots=json.loads(slots);assignment=json.loads(assignment)
        if sha256(_canonical({'slots':slots,'assignment':assignment,'bindings':bindings}).encode()).hexdigest()!=digest:
            raise ValueError('Proposal data invalid')
        if verifier.current_bindings(db,host,group_id,revision)!=bindings or _fingerprint(db,group_id)!=fingerprint:
            raise ValueError('Group changed')
        checked=verifier.verify_in_transaction(db,host,group_id,revision,slots,assignment)
        if checked['status']!='VERIFIED':raise ValueError('Group needs review')
        return slots,assignment,checked
    except (ValueError,TypeError,KeyError,groups.GroupConflict):
        raise groups.GroupConflict('Proposal is stale or needs review.') from None

def _changes(db,group_id,slots,assignment):
    changes=[]
    member_ids=list(dict.fromkeys(slot['member_id'] for slot in slots))
    for member_id in member_ids:
        member=db.execute('SELECT user_id,selection_revision FROM collaborative_members_v1 WHERE group_id=? AND member_id=?',(group_id,member_id)).fetchone()
        if not member:raise groups.GroupConflict('Group changed.')
        old=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,member[0])).fetchall()
        desired=sorted((dish,slot['quantity']) for slot,dish in zip(slots,assignment) if slot['member_id']==member_id)
        if len({dish for dish,_ in desired})!=len(desired):raise groups.GroupConflict('Duplicate participant selection.')
        if any(locked and (dish,qty) not in desired for dish,qty,locked in old):raise groups.GroupConflict('Unlock protected selections first.')
        if [(dish,qty) for dish,qty,_ in old]!=desired:
            locked_ids={dish for dish,_,locked in old if locked}
            before=[{'dish_id':dish,'quantity':qty,'locked':bool(locked)} for dish,qty,locked in old]
            after=[{'dish_id':dish,'quantity':qty,'locked':dish in locked_ids} for dish,qty in desired]
            changes.append({'user_id':member[0],'member_id':member_id,'selection_revision':member[1],
                            'before':before[0] if len(before)==1 else None,'after':after[0],
                            'before_items':before,'after_items':after})
    return changes

def create(path,uid,bearer,group_id,revision,slots,assignment,expected_bindings,*,now=None):
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        return create_in_transaction(db,uid,bearer,group_id,revision,slots,assignment,expected_bindings,now=now)


def create_in_transaction(db,uid,bearer,group_id,revision,slots,assignment,expected_bindings,*,now=None):
    """Create the standard reviewed proposal within an existing write transaction."""
    if not db.in_transaction:raise groups.GroupConflict('Transaction required.')
    stamp=time.time() if now is None else now
    _actor(db,uid,bearer)
    group=groups._group(db,uid,group_id,revision,host=True)
    bindings=verifier.current_bindings(db,uid,group_id,revision)
    if bindings!=expected_bindings:raise groups.GroupConflict('Group changed. Review again.')
    checked=verifier.verify_in_transaction(db,uid,group_id,revision,slots,assignment)
    if checked['status']!='VERIFIED':raise groups.GroupConflict('Group basket cannot be verified.')
    changes=_changes(db,group_id,slots,assignment)
    if not changes:raise groups.GroupConflict('No selection changes to review.')
    if db.execute("SELECT count(*) FROM group_proposals_v1 WHERE group_id=? AND state='PREPARED' AND expires_at>?",(group_id,stamp)).fetchone()[0]>=10:
        raise groups.GroupConflict('Too many pending group reviews.')
    proposal_id=secrets.token_urlsafe(24);encoded={'slots':slots,'assignment':assignment,'bindings':bindings}
    digest=sha256(_canonical(encoded).encode()).hexdigest()
    db.execute('INSERT INTO group_proposals_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (proposal_id,group_id,uid,group[1],_canonical(bindings),_fingerprint(db,group_id),_canonical(slots),_canonical(assignment),digest,'PREPARED',None,stamp+TTL,stamp))
    return {'proposal_id':proposal_id,'status':'PREPARED','expires_at':stamp+TTL,'affected_members':len(changes),'subtotal_paise':checked['subtotal_paise'],'checkout_authorization':'NOT_GRANTED'}

def inspect(path,uid,group_id,proposal_id,*,now=None,bearer_digest=None):
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);row=_state(db,uid,group_id,proposal_id,now=now)
        if row[7]=='COMMITTED':return {'proposal_id':proposal_id,'status':'COMMITTED','result_revision':row[8],'checkout_authorization':'NOT_GRANTED'}
        slots,assignment,checked=_validate(db,uid,group_id,row);changes=_changes(db,group_id,slots,assignment)
        approved={x[0] for x in db.execute('SELECT user_id FROM group_proposal_approvals_v1 WHERE proposal_id=?',(proposal_id,)).fetchall()}
        return {'proposal_id':proposal_id,'status':'PREPARED','subtotal_paise':checked['subtotal_paise'],
                'changes':[{'member_id':item['member_id'],'mine':item['user_id']==uid,'before':item['before'],'after':item['after'], 'before_items':item['before_items'],'after_items':item['after_items'],'approved':item['user_id'] in approved} for item in changes],
                'approval_required':any(item['user_id']==uid and uid not in approved for item in changes),
                'all_approved':all(item['user_id'] in approved for item in changes),'expires_at':row[9],'checkout_authorization':'NOT_GRANTED'}

def list_active(path,uid,group_id,*,bearer_digest=None):
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');groups._authority(db,uid,bearer_digest);groups._id(group_id)
        if not db.execute('SELECT 1 FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchone():raise groups.GroupConflict('Group unavailable.')
        rows=db.execute("SELECT proposal_id FROM group_proposals_v1 WHERE group_id=? AND (state='COMMITTED' OR (state='PREPARED' AND expires_at>? AND EXISTS(SELECT 1 FROM collaborative_groups_v1 g WHERE g.group_id=group_proposals_v1.group_id AND g.state='ACTIVE'))) ORDER BY created_at DESC LIMIT 10",(group_id,time.time())).fetchall()
    return {'proposal_ids':[row[0] for row in rows]}

def approve(path,uid,bearer,group_id,proposal_id,*,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_actor(db,uid,bearer);row=_state(db,uid,group_id,proposal_id,now=stamp)
        if row[7]!='PREPARED':raise groups.GroupConflict('Proposal is no longer pending.')
        slots,assignment,_=_validate(db,uid,group_id,row);changes=_changes(db,group_id,slots,assignment)
        own=next((item for item in changes if item['user_id']==uid),None)
        if not own:raise groups.GroupConflict('No personal change requires your approval.')
        db.execute('INSERT OR IGNORE INTO group_proposal_approvals_v1 VALUES(?,?,?,?)',(proposal_id,uid,own['selection_revision'],stamp))
        return {'status':'APPROVED','proposal_id':proposal_id,'checkout_authorization':'NOT_GRANTED'}

def apply(path,uid,bearer,group_id,proposal_id,*,now=None):
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_actor(db,uid,bearer);row=_state(db,uid,group_id,proposal_id,host=True,now=stamp)
        if row[7]=='COMMITTED':
            from backend import group_decision_receipts
            return {'status':'COMMITTED','proposal_id':proposal_id,'result_revision':row[8],
                    'receipt_id':group_decision_receipts.find(db,group_id,'PROPOSAL_APPLIED',proposal_id),
                    'replayed':True,'checkout_authorization':'NOT_GRANTED'}
        slots,assignment,_=_validate(db,uid,group_id,row);changes=_changes(db,group_id,slots,assignment)
        approvals=dict(db.execute('SELECT user_id,selection_revision FROM group_proposal_approvals_v1 WHERE proposal_id=?',(proposal_id,)).fetchall())
        if any(approvals.get(item['user_id'])!=item['selection_revision'] for item in changes):raise groups.GroupConflict('Each affected participant must approve.')
        from backend import group_decision_receipts
        approval_refs=[{'member_id':item['member_id'],'user_id':item['user_id'],'selection_revision':item['selection_revision']} for item in changes]
        evidence=group_decision_receipts.capture(db,uid,group_id,row[1],slots,assignment,event='PROPOSAL_APPLIED',operation_ref=proposal_id,approvals=approval_refs)
        for item in changes:
            db.execute('DELETE FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,item['user_id']))
            db.executemany('INSERT INTO collaborative_selections_v1 VALUES(?,?,?,?,?)',[(group_id,item['user_id'],choice['dish_id'],choice['quantity'],int(choice['locked'])) for choice in item['after_items']])
            db.execute('UPDATE collaborative_members_v1 SET selection_revision=selection_revision+1 WHERE group_id=? AND user_id=?',(group_id,item['user_id']))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        result=row[1]+1
        db.execute("UPDATE group_proposals_v1 SET state='COMMITTED',result_revision=? WHERE proposal_id=? AND state='PREPARED'",(result,proposal_id))
        receipt=group_decision_receipts.store(db,evidence)
        return {'status':'COMMITTED','proposal_id':proposal_id,'result_revision':result,'receipt_id':receipt,'replayed':False,'checkout_authorization':'NOT_GRANTED'}
