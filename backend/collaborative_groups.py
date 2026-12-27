"""Owner-authorized, versioned shared planning. It never places orders.

Invitation bearer credentials are generated once and persisted only as hashes.
All basket writes recheck current account/catalog facts inside a SQLite write
transaction. This module does not grant checkout authorization.
"""
from contextlib import closing
from hashlib import sha256
import re
import json
import secrets
import time
from backend import commerce
from backend.dev_api import connect


class GroupConflict(Exception):
    pass


_ID=re.compile(r'^[A-Za-z0-9_-]{20,80}$')
_MAX_MEMBERS=20


def _id(value):
    if not isinstance(value,str) or not _ID.fullmatch(value):raise GroupConflict('Group information unavailable.')
    return value


def _budget(value):
    if value is not None and (type(value) is not int or not 0<=value<=1_000_000_000):raise GroupConflict('Invalid budget.')
    return value


def _authority(db,uid,bearer_digest):
    """Check request authority under the same lock as the group operation."""
    if bearer_digest is not None:
        from backend import transaction_authority
        if not transaction_authority.valid(db,uid,bearer_digest):
            raise GroupConflict('Authorization expired or revoked.')


def _group(db,uid,group_id,expected=None,host=False):
    _id(group_id)
    row=db.execute('''SELECT g.host_user_id,g.revision,g.shared_budget_paise,g.state,m.role,m.member_id,m.selection_revision,m.budget_paise
        FROM collaborative_groups_v1 g JOIN collaborative_members_v1 m ON m.group_id=g.group_id
        WHERE g.group_id=? AND m.user_id=?''',(group_id,uid)).fetchone()
    if not row or row[3]!='ACTIVE' or host and row[4]!='HOST':raise GroupConflict('Group information unavailable.')
    if expected is not None and (type(expected) is not int or expected!=row[1]):raise GroupConflict('Group changed. Refresh and try again.')
    return row


def multiple_restaurants(db,group_id):
    row=db.execute('SELECT allow_multiple FROM group_restaurant_policy_v1 WHERE group_id=?',(group_id,)).fetchone()
    return bool(row and row[0])


def set_restaurant_policy(path,uid,group_id,expected_revision,allow_multiple,*,bearer_digest=None):
    """Explicit host choice; changing it invalidates existing reviews."""
    if type(allow_multiple) is not bool:raise GroupConflict('Invalid restaurant policy.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision,host=True)
        db.execute('INSERT INTO group_restaurant_policy_v1 VALUES(?,?) ON CONFLICT(group_id) DO UPDATE SET allow_multiple=excluded.allow_multiple',(group_id,int(allow_multiple)))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'revision':row[1]+1,'allow_multiple_restaurants':allow_multiple,'checkout_authorization':'NOT_GRANTED'}


def create(path,uid,shared_budget_paise=None,*,bearer_digest=None):
    budget=_budget(shared_budget_paise)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        _authority(db,uid,bearer_digest)
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():raise GroupConflict('Account unavailable.')
        group_id=secrets.token_urlsafe(24);member_id=secrets.token_urlsafe(24)
        db.execute("INSERT INTO collaborative_groups_v1 VALUES(?,?,1,?,'ACTIVE',?)",(group_id,uid,budget,time.time()))
        db.execute("INSERT INTO collaborative_members_v1 VALUES(?,?,?,'HOST',0,NULL)",(group_id,uid,member_id))
        return {'group_id':group_id,'member_id':member_id,'revision':1,'role':'HOST','checkout_authorization':'NOT_GRANTED'}


def invite(path,uid,group_id,expected_revision,ttl_seconds=3600,*,bearer_digest=None):
    if type(ttl_seconds) is not int or not 60<=ttl_seconds<=604800:raise GroupConflict('Invalid invitation expiry.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision,host=True)
        if db.execute('SELECT count(*) FROM collaborative_invites_v1 WHERE group_id=? AND revoked=0 AND used_by IS NULL AND expires_at>?',(group_id,time.time())).fetchone()[0]>=20:raise GroupConflict('Invitation limit reached.')
        token=secrets.token_urlsafe(32);invite_id=secrets.token_urlsafe(24);now=time.time()
        db.execute('INSERT INTO collaborative_invites_v1 VALUES(?,?,?,?,0,NULL,?)',(invite_id,group_id,sha256(token.encode()).hexdigest(),now+ttl_seconds,now))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'invite_id':invite_id,'token':token,'expires_at':now+ttl_seconds,'revision':row[1]+1}


def join(path,uid,token,*,bearer_digest=None):
    if not isinstance(token,str) or not _ID.fullmatch(token):raise GroupConflict('Invitation unavailable.')
    digest=sha256(token.encode()).hexdigest()
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        _authority(db,uid,bearer_digest)
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():raise GroupConflict('Account unavailable.')
        row=db.execute('''SELECT i.group_id,i.expires_at,i.revoked,i.used_by,g.state,g.revision
            FROM collaborative_invites_v1 i JOIN collaborative_groups_v1 g ON g.group_id=i.group_id WHERE i.token_hash=?''',(digest,)).fetchone()
        if not row or row[1]<=time.time() or row[2] or row[4]!='ACTIVE':raise GroupConflict('Invitation unavailable.')
        member=db.execute('SELECT member_id,role FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(row[0],uid)).fetchone()
        if row[3] is not None and (row[3]!=uid or member is None):raise GroupConflict('Invitation unavailable.')
        if member:
            if row[3] is None:db.execute('UPDATE collaborative_invites_v1 SET used_by=? WHERE token_hash=?',(uid,digest))
            return {'group_id':row[0],'member_id':member[0],'role':member[1],'revision':row[5]}
        if db.execute('SELECT count(*) FROM collaborative_members_v1 WHERE group_id=?',(row[0],)).fetchone()[0]>=_MAX_MEMBERS:raise GroupConflict('Group is full.')
        from backend import group_shared_basket
        host=db.execute('SELECT host_user_id FROM collaborative_groups_v1 WHERE group_id=?',(row[0],)).fetchone()[0]
        stamp=time.time()
        evidence=group_shared_basket.capture_membership_consent(db,host,row[0],row[5],stamp)
        member_id=secrets.token_urlsafe(24)
        db.execute("INSERT INTO collaborative_members_v1 VALUES(?,?,?,'PARTICIPANT',0,NULL)",(row[0],uid,member_id))
        db.execute('UPDATE collaborative_invites_v1 SET used_by=? WHERE token_hash=?',(uid,digest))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(row[0],))
        group_shared_basket.seed_membership_consent(db,host,row[0],row[5]+1,stamp,evidence)
        return {'group_id':row[0],'member_id':member_id,'role':'PARTICIPANT','revision':row[5]+1}


def revoke(path,uid,group_id,invite_id,expected_revision,*,bearer_digest=None):
    _id(invite_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision,host=True)
        if db.execute('UPDATE collaborative_invites_v1 SET revoked=1 WHERE group_id=? AND invite_id=? AND revoked=0',(group_id,invite_id)).rowcount!=1:raise GroupConflict('Invitation unavailable.')
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'revision':row[1]+1}


def remove_member(path,uid,group_id,member_id,expected_revision,*,bearer_digest=None):
    _id(member_id)
    stamp=time.time()
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision,host=True)
        member=db.execute("SELECT user_id FROM collaborative_members_v1 WHERE group_id=? AND member_id=? AND role='PARTICIPANT'",(group_id,member_id)).fetchone()
        if not member:raise GroupConflict('Participant unavailable.')
        if db.execute('SELECT 1 FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? AND locked=1 LIMIT 1',(group_id,member[0])).fetchone():
            raise GroupConflict('The participant must unlock their protected selections before removal.')
        if db.execute('SELECT 1 FROM group_shared_selection_locks_v1 WHERE group_id=? AND member_id=? LIMIT 1',(group_id,member_id)).fetchone():
            raise GroupConflict('The participant must unlock their shared selection before leaving.')
        has_basket=db.execute('SELECT 1 FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
        scoped=None
        if has_basket:
            if db.execute('SELECT 1 FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? LIMIT 1',(group_id,member[0])).fetchone():
                raise GroupConflict('Review and approve removing the participant’s personal selections before removal.')
            # Preserve the ability to review changes with all affected members.
            # Removing an owner first would orphan their share and prevent a
            # subsequent basket review from obtaining their approval.
            from backend import group_fractional_checkout
            evidence=group_fractional_checkout._capture(db,uid,group_id,expected_revision,now=stamp)
            selections=evidence.get('selections') if evidence.get('version')==2 else [evidence['selection']]
            if any(share['member_id']==member_id for selection in selections for share in selection['shares']):
                raise GroupConflict('Review and approve removing the participant’s shared portions before removal.')
            from backend.group_shared_basket import capture_membership_consent
            scoped=capture_membership_consent(db,uid,group_id,expected_revision,stamp)
        # Explicitly remove selections even if database foreign keys are disabled.
        db.execute('DELETE FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,member[0]))
        db.execute('DELETE FROM collaborative_requirements_v1 WHERE group_id=? AND user_id=?',(group_id,member[0]))
        db.execute('DELETE FROM collaborative_members_v1 WHERE group_id=? AND user_id=?',(group_id,member[0]))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        if has_basket:
            from backend.group_shared_basket import carry_departure_consent,seed_membership_consent
            if not carry_departure_consent(db,uid,group_id,row[1]+1,member_id,host_removal=True,stamp=stamp):
                seed_membership_consent(db,uid,group_id,row[1]+1,stamp,scoped)
        return {'revision':row[1]+1}


def leave_reviewed(path,uid,group_id,expected_revision,*,bearer_digest=None,now=None):
    """Leave only after the approved basket excludes this participant.

    No share or personal selection is transferred by this action. Changing
    membership invalidates prior previews and reviews.
    """
    from backend import group_fractional_checkout
    stamp=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);group=_group(db,uid,group_id,expected_revision)
        if group[4]!='PARTICIPANT':raise GroupConflict('The host cannot leave this group.')
        if db.execute('SELECT 1 FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? LIMIT 1',(group_id,uid)).fetchone():
            raise GroupConflict('Remove your personal selections explicitly before leaving.')
        if db.execute('SELECT 1 FROM group_shared_selection_locks_v1 WHERE group_id=? AND member_id=? LIMIT 1',(group_id,group[5])).fetchone():
            raise GroupConflict('Unlock your shared selections before leaving.')
        has_basket=db.execute('SELECT 1 FROM group_fractional_selections_v1 WHERE group_id=? AND active=1',(group_id,)).fetchone()
        scoped=None
        if has_basket:
            evidence=group_fractional_checkout._capture(db,group[0],group_id,expected_revision,now=stamp)
            selections=evidence.get('selections') if evidence.get('version')==2 else [evidence['selection']]
            if any(share['member_id']==group[5] for selection in selections for share in selection['shares']):
                raise GroupConflict('The group must review and approve removing your shared portions before you leave.')
            from backend.group_shared_basket import capture_membership_consent
            scoped=capture_membership_consent(db,group[0],group_id,expected_revision,stamp)
        db.execute('DELETE FROM collaborative_requirements_v1 WHERE group_id=? AND user_id=?',(group_id,uid))
        if db.execute("DELETE FROM collaborative_members_v1 WHERE group_id=? AND user_id=? AND role='PARTICIPANT'",(group_id,uid)).rowcount!=1:
            raise GroupConflict('Participant changed.')
        if db.execute("UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group_id,expected_revision)).rowcount!=1:
            raise GroupConflict('Group changed.')
        if has_basket:
            from backend.group_shared_basket import carry_departure_consent,seed_membership_consent
            if not carry_departure_consent(db,group[0],group_id,expected_revision+1,group[5],host_removal=False,stamp=stamp):
                seed_membership_consent(db,group[0],group_id,expected_revision+1,stamp,scoped)
        return {'status':'LEFT','group_revision':expected_revision+1,'checkout_authorization':'NOT_GRANTED'}


def set_budget(path,uid,group_id,expected_revision,budget_paise,*,shared=False,bearer_digest=None):
    _budget(budget_paise)
    if type(shared) is not bool:raise GroupConflict('Invalid budget scope.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision,host=shared)
        if shared:db.execute('UPDATE collaborative_groups_v1 SET shared_budget_paise=? WHERE group_id=?',(budget_paise,group_id))
        else:db.execute('UPDATE collaborative_members_v1 SET budget_paise=? WHERE group_id=? AND user_id=?',(budget_paise,group_id,uid))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'revision':row[1]+1,'message':'Review the group basket against current requirements.'}


_FIELDS={'diet','allergens','quantity','min_spice_level','max_spice_level','max_eta_minutes','cuisine'}


def _validated_requirements(payload,revision):
    """Turn participant-supplied constraints into the existing canonical state."""
    from backend.request_intelligence import Requirement, RequestState
    if not isinstance(payload,dict) or set(payload)-_FIELDS:
        raise GroupConflict('Invalid personal requirements.')
    values={key:value for key,value in payload.items() if value is not None and value!=[] and value!=''}
    try:
        requirements=[Requirement(field=key,value=value,scope='request',source='conversation',revision=revision,
                                  review='unreviewed',hard=key!='cuisine') for key,value in values.items()]
        state=RequestState(revision=revision,requirements=requirements)
        if ('min_spice_level' in values and 'max_spice_level' in values and
                values['min_spice_level']>values['max_spice_level']):raise ValueError('Invalid spice range')
        return state, {item.field:item.value for item in state.requirements}
    except (ValueError,TypeError):
        raise GroupConflict('Invalid personal requirements.') from None


def _requirements(db,uid,group_id):
    row=db.execute('SELECT requirement_id,revision,payload FROM collaborative_requirements_v1 WHERE group_id=? AND user_id=?',
                   (group_id,uid)).fetchone()
    if not row:return {'requirement_id':None,'revision':0,'values':{}}
    try:
        state,values=_validated_requirements(json.loads(row[2]),row[1])
    except (ValueError,TypeError,GroupConflict):raise GroupConflict('Personal requirements are unavailable.') from None
    return {'requirement_id':row[0],'revision':row[1],'values':values}


def set_requirements(path,uid,group_id,expected_revision,expected_requirements_revision,requirements,*,bearer_digest=None):
    """Replace only the authenticated participant's own scoped requirements.

    Existing selections are not automatically removed when requirements change.
    They become NEEDS_REVIEW until checked against the new state.
    """
    if type(expected_requirements_revision) is not int or expected_requirements_revision<0:
        raise GroupConflict('Invalid requirements revision.')
    state,values=_validated_requirements(requirements,expected_requirements_revision+1)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision)
        previous=_requirements(db,uid,group_id)
        if previous['revision']!=expected_requirements_revision:raise GroupConflict('Requirements changed. Refresh and try again.')
        identity=previous['requirement_id'] or secrets.token_urlsafe(24)
        db.execute('''INSERT INTO collaborative_requirements_v1 VALUES(?,?,?,?,?)
            ON CONFLICT(group_id,user_id) DO UPDATE SET revision=excluded.revision,payload=excluded.payload''',
            (group_id,uid,identity,expected_requirements_revision+1,json.dumps(values,ensure_ascii=False,sort_keys=True,separators=(',',':'))))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'revision':row[1]+1,'requirements_revision':expected_requirements_revision+1,
                'requirement_id':identity,'status':'REVIEW_REQUIRED','checkout_authorization':'NOT_GRANTED'}


def _effective_policy(db,uid,budget,group_id):
    from backend import request_intelligence
    user=commerce.profile(db,uid);conf=commerce.settings(db,uid)
    if budget is not None:conf['budget_paise']=min(budget,conf['budget_paise'] if conf['budget_paise'] is not None else user['budget']*100)
    owned=_requirements(db,uid,group_id)
    quantity=None
    if owned['revision']:
        state,_=_validated_requirements(owned['values'],owned['revision'])
        composed=request_intelligence.compose(user,conf,state)
        if composed['status']!='READY':raise commerce.Rejected('Personal requirements require review.')
        quantity=composed['quantity']
        diets=composed['diet_requirements']; levels={'nonveg':0,'eggetarian':1,'veg':2,'jain':3}
        if diets:conf['request_diet']=max(diets,key=lambda diet:levels[diet])
        conf['request_allergens']=composed['allergens']
        for field in ('budget_paise','per_item_budget_paise','min_spice_level','max_spice_level','max_eta_minutes'):
            conf[field]=composed[field]
    return user,conf,quantity,owned['values'].get('cuisine')


def _snapshot(db,uid,items,budget,restaurants,group_id):
    user,conf,quantity,_=_effective_policy(db,uid,budget,group_id)
    if quantity is not None and sum(items.values())!=quantity:
        raise commerce.Rejected('Personal portion requirement is not met.')
    if multiple_restaurants(db,group_id):
        from backend import group_multi_snapshot
        return group_multi_snapshot.snapshot(user,conf,items,restaurants)
    return commerce.snapshot(user,conf,items,restaurants,require_items=False)


def select(path,uid,group_id,expected_revision,expected_selection_revision,items,*,bearer_digest=None):
    if not isinstance(items,list) or len(items)>20:raise GroupConflict('Invalid selections.')
    choices={}
    for item in items:
        if not isinstance(item,dict) or set(item)!={'dish_id','quantity','locked'}:raise GroupConflict('Invalid selections.')
        dish=item['dish_id'];qty=item['quantity'];locked=item['locked']
        if not isinstance(dish,str) or not 1<=len(dish)<=120 or dish in choices or type(qty) is not int or not 1<=qty<=20 or type(locked) is not bool:raise GroupConflict('Invalid selections.')
        choices[dish]=(qty,locked)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id,expected_revision)
        if type(expected_selection_revision) is not int or expected_selection_revision!=row[6]:raise GroupConflict('Selections changed. Refresh and try again.')
        old=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,uid)).fetchall()
        for dish,qty,locked in old:
            if locked and (dish not in choices or choices[dish][0]!=qty):raise GroupConflict('Unlock a protected selection before changing it.')
        restaurants=commerce.catalog(db)
        try:_snapshot(db,uid,{dish:value[0] for dish,value in choices.items()},row[7],restaurants,group_id)
        except commerce.Rejected:raise GroupConflict('Selections do not meet current requirements. Review them.') from None
        db.execute('DELETE FROM collaborative_selections_v1 WHERE group_id=? AND user_id=?',(group_id,uid))
        db.executemany('INSERT INTO collaborative_selections_v1 VALUES(?,?,?,?,?)',[(group_id,uid,dish,qty,int(locked)) for dish,(qty,locked) in choices.items()])
        db.execute('UPDATE collaborative_members_v1 SET selection_revision=selection_revision+1 WHERE group_id=? AND user_id=?',(group_id,uid))
        db.execute('UPDATE collaborative_groups_v1 SET revision=revision+1 WHERE group_id=?',(group_id,))
        return {'revision':row[1]+1,'selection_revision':row[6]+1,'checkout_authorization':'NOT_GRANTED'}


def inspect(path,uid,group_id,*,bearer_digest=None):
    # Write lock because existing commerce.settings lazily creates a settings row.
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest);row=_group(db,uid,group_id)
        restaurants=commerce.catalog(db);members=[];total=0;valid=True
        for user_id,member_id,role,revision,budget in db.execute('SELECT user_id,member_id,role,selection_revision,budget_paise FROM collaborative_members_v1 WHERE group_id=? ORDER BY member_id',(group_id,)).fetchall():
            selected=db.execute('SELECT dish_id,quantity,locked FROM collaborative_selections_v1 WHERE group_id=? AND user_id=? ORDER BY dish_id',(group_id,user_id)).fetchall()
            item_map={dish:qty for dish,qty,locked in selected}
            try:
                snap=_snapshot(db,user_id,item_map,budget,restaurants,group_id);subtotal=snap['total_paise'];total+=subtotal;status='CURRENT'
            except commerce.Rejected:
                subtotal=None;valid=False;status='NEEDS_REVIEW'
            members.append({'member_id':member_id,'role':role,'mine':user_id==uid,'selection_revision':revision,
                            'items':[{'dish_id':d,'quantity':q,'locked':bool(lock)} for d,q,lock in selected],
                            'subtotal_paise':subtotal,'status':status})
        within_budget=valid and (row[2] is None or total<=row[2])
        return {'group_id':group_id,'revision':row[1],'role':row[4],'member_id':row[5],
                'allow_multiple_restaurants':multiple_restaurants(db,group_id),
                'own_requirements':_requirements(db,uid,group_id),
                'selection_revision':row[6],'personal_budget_paise':row[7], 'shared_budget_paise':row[2],
                'members':members,'subtotal_paise':total if valid else None,
                'budget_status':'WITHIN_LIMIT' if within_budget else 'NEEDS_REVIEW',
                'checkout_available':False,'checkout_authorization':'NOT_GRANTED'}
