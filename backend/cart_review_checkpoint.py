"""Owner-scoped saved review intent; never mutation or checkout authority.

The captured intent comes from a server-stored proposal, not browser input.
After an explicit customer action it can produce a new, current review. A
stale or missing earlier outcome never causes an automatic replay.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time

from backend import cart_lifecycle, commerce, contract_recovery, proposals, transaction_authority, workflow_context
from backend.dev_api import connect

TTL=1800
LIMIT=64


def _intent(kind,p):
    if kind=='cart_edit' and p.get('kind')=='cart_edit':
        c=p['cart_change']; op=c['operation']; qty=c['after_quantity'] if op=='set' else None
        if op not in ('set','remove') or not isinstance(c['dish_id'],str) or (op=='set' and (type(qty) is not int or not 1<=qty<=20)):raise ValueError()
        return {'target':c['dish_id'],'cart_edit':{'operation':op,'quantity':qty}}
    if kind=='targeted_repair' and p.get('kind')=='repair':
        c=p['targeted_replacement']
        if not isinstance(c['target_dish_id'],str) or not isinstance(c['preferences'],dict):raise ValueError()
        return {'target':c['target_dish_id'],'targeted_filters':c['preferences']}
    if kind=='conversational_requirements' and p.get('kind')==kind:
        if not isinstance(p['order_restrictions'],dict):raise ValueError()
        return {'order_restrictions':p['order_restrictions']}
    raise ValueError()


def _authority(db,uid,bearer_digest):
    if not isinstance(bearer_digest,str) or not transaction_authority.valid(db,uid,bearer_digest):raise commerce.Rejected('Session unavailable.')


def capture(path,uid,kind,token,*,bearer_digest):
    if type(uid) is not int or uid<1 or not isinstance(token,str) or not token:raise commerce.Rejected('Review unavailable.')
    digest=sha256(token.encode()).hexdigest();now=time.time()
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest)
        row=db.execute('SELECT state_hash,proposal,expires_at,consumed FROM cart_proposals WHERE token_hash=? AND user_id=?',(digest,uid)).fetchone()
        if not row or row[3] or row[2]<=now:raise commerce.Rejected('Review unavailable.')
        try:intent=_intent(kind,json.loads(row[1]))
        except (ValueError,KeyError,TypeError):raise commerce.Rejected('Review cannot be saved.') from None
        db.execute('DELETE FROM cart_review_checkpoints_v1 WHERE owner_id=? AND (closed=1 OR expires_at<=?)',(uid,now))
        if db.execute('SELECT count(*) FROM cart_review_checkpoints_v1 WHERE owner_id=?',(uid,)).fetchone()[0]>=LIMIT:raise commerce.Rejected('Too many saved reviews.')
        context=workflow_context.CURRENT.get();workflow=None
        if context is not None and context.owner_id==uid and context.journal_started:workflow=context.workflow_id
        binding=getattr(db,'recovery_binding',None);epoch=binding.get('epoch') if binding else None
        ident=secrets.token_urlsafe(24)
        db.execute('INSERT INTO cart_review_checkpoints_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,0)',
            (ident,uid,1,kind,commerce.canonical(intent),row[0],digest,epoch,workflow,now,now+TTL))
        return {'checkpoint_id':ident,'revision':1,'expires_at':now+TTL}


def list_owner(path,uid,*,bearer_digest):
    with closing(connect(path,mode='ro')) as db:
        _authority(db,uid,bearer_digest)
        rows=db.execute('''SELECT checkpoint_id,revision,kind,created_at,expires_at FROM cart_review_checkpoints_v1
          WHERE owner_id=? AND closed=0 AND expires_at>? ORDER BY created_at DESC LIMIT ?''',(uid,time.time(),LIMIT)).fetchall()
        return [{'checkpoint_id':r[0],'revision':r[1],'kind':r[2],'created_at':r[3],'expires_at':r[4]} for r in rows]


def inspect(path,uid,ident,revision,*,bearer_digest):
    if not isinstance(ident,str) or not 16<=len(ident)<=120 or type(revision) is not int or revision<1:raise commerce.Rejected('Saved review unavailable.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest)
        row=db.execute('''SELECT kind,intent_json,state_hash,proposal_hash,recovery_epoch,workflow_id,expires_at,revision,closed
          FROM cart_review_checkpoints_v1 WHERE checkpoint_id=? AND owner_id=?''',(ident,uid)).fetchone()
        if not row or row[7]!=revision or row[8] or row[6]<=time.time():raise commerce.Rejected('Saved review unavailable or expired.')
        epoch=getattr(db,'recovery_binding',None);epoch=epoch.get('epoch') if epoch else None
        if row[4]!=epoch:raise commerce.Rejected('Recovery generation changed.')
        try:contract_recovery.assert_clear(db,uid)
        except contract_recovery.Pending:raise commerce.Rejected('An earlier order change needs checking.') from None
        if cart_lifecycle.pending(db,uid):raise commerce.Rejected('An earlier cart edit needs checking.')
        if row[5]:
            if not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=?',(row[5],uid)).fetchone():raise commerce.Rejected('Earlier workflow evidence unavailable.')
            if db.execute("SELECT 1 FROM provider_tool_admissions_v1 WHERE workflow_id=? AND state='ADMITTED' AND tool NOT IN ('view_cart','search_restaurants','get_menu','track_order') LIMIT 1",(row[5],)).fetchone():raise commerce.Rejected('An earlier operation remains unresolved.')
        old=db.execute('SELECT consumed FROM cart_proposals WHERE token_hash=? AND user_id=?',(row[3],uid)).fetchone()
        if not old:raise commerce.Rejected('Earlier review outcome unavailable; inspect the cart and start a new request.')
        if db.execute('SELECT 1 FROM proposal_operation_outcomes_v1 WHERE user_id=? AND proposal_hash=?',(uid,row[3])).fetchone():
            raise commerce.Rejected('The earlier review has a recorded outcome; inspect the cart.')
        if old[0]:raise commerce.Rejected('The earlier review was already processed; inspect the cart.')
        db.execute('SAVEPOINT checkpoint_facts')
        try:
            _,conf,_,_,fingerprint=proposals.current(db,uid)
        finally:
            db.execute('ROLLBACK TO checkpoint_facts');db.execute('RELEASE checkpoint_facts')
        try:intent=json.loads(row[1]);
        except (TypeError,ValueError):raise commerce.Rejected('Saved review is invalid.') from None
        if row[0] not in ('cart_edit','targeted_repair','conversational_requirements') or not isinstance(intent,dict):raise commerce.Rejected('Saved review is invalid.')
        return {'kind':row[0],'intent':intent,'state_hash':fingerprint,'cart_version':conf['version'],'state_changed':fingerprint!=row[2]}


def close(path,uid,ident,revision,*,bearer_digest):
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_authority(db,uid,bearer_digest)
        if db.execute('UPDATE cart_review_checkpoints_v1 SET closed=1,revision=revision+1 WHERE checkpoint_id=? AND owner_id=? AND revision=? AND closed=0 AND expires_at>?',(ident,uid,revision,time.time())).rowcount!=1:
            raise commerce.Rejected('Saved review changed.')
