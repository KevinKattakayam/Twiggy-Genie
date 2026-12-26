"""Restart-safe, read-only recommendation review references.

Only server-observed candidate IDs and restaurant IDs are saved. A resume uses
a fresh owner/session lease, checks the old workflow, account/cart/catalog and
recovery identity, and independently verifies candidates again. The returned
evidence grants no selection, mutation or checkout authority. Changed state
requires a new search. No prompts, tool output or model responses are saved.
"""
from contextlib import closing
from hashlib import sha256
import json
import secrets
import time

from backend import catalog_revision, commerce, request_checkpoint, request_intelligence
from backend.dev_api import connect

MAX_CANDIDATES=20
MAX_REVIEW_SECONDS=300


def _available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recommendation_review_checkpoints_v1'").fetchone())


def _unresolved_commerce(db,uid,stamp):
    # A missing acknowledgement is not proof of noncommit. This remains
    # read-only; it neither resolves nor redispatches an operation.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='genie_recovery'").fetchone():
        if db.execute('''SELECT 1 FROM genie_recovery r WHERE r.user_id=? AND r.expires_at>?
                         AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.user_id=r.user_id
                                         AND o.confirmation_hash=r.confirmation_hash) LIMIT 1''',(uid,stamp)).fetchone():
            return True
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_cancellation_operations_v1'").fetchone():
        if db.execute("SELECT 1 FROM order_cancellation_operations_v1 WHERE user_id=? AND state IN ('PREPARED','DISPATCH_PENDING') LIMIT 1",(uid,)).fetchone():
            return True
    return False


def _refs(context):
    candidates=context.get('candidates');restaurants=context.get('restaurant_ids')
    if (not isinstance(candidates,list) or not 1<=len(candidates)<=MAX_CANDIDATES
        or any(not isinstance(x,str) or not 1<=len(x)<=120 for x in candidates)
        or len(set(candidates))!=len(candidates) or not isinstance(restaurants,dict)
        or set(restaurants)!=set(candidates)
        or any(not isinstance(v,str) or not 1<=len(v)<=120 for v in restaurants.values())):
        raise commerce.Rejected('Recommendation review is unavailable.')
    return [{'dish_id':candidate,'restaurant_id':restaurants[candidate]} for candidate in candidates]


def capture(path,session,*,verified_candidates,now=None,monotonic=None):
    """Capture only an existing server-created recommendation context.

    Caller holds the owning Genie session lock and invokes this only after
    successful independent recommendation verification. Do not expose this as
    a client-supplied candidate-list endpoint.
    """
    from backend import approval_workflow_fences, request_store
    stamp=time.time() if now is None else now
    mono=time.monotonic() if monotonic is None else monotonic
    uid=session.get('uid');token=session.get('token');ctx=session.get('recommendation_context')
    if type(uid) is not int or uid<1 or not isinstance(token,str) or not token or not isinstance(ctx,dict) or ctx.get('owner')!=uid:
        raise commerce.Rejected('Recommendation review is unavailable.')
    request_id=ctx.get('request_id');revision=ctx.get('draft_revision');remaining=ctx.get('expires',0)-mono
    if (not isinstance(request_id,str) or type(revision) is not int or revision<1
        or not isinstance(remaining,(int,float)) or not 0<remaining<=MAX_REVIEW_SECONDS):
        raise commerce.Rejected('Recommendation review is unavailable.')
    owned_refs=_refs(ctx)
    if (not isinstance(verified_candidates,list) or not verified_candidates
        or len(verified_candidates)>MAX_CANDIDATES
        or any(not isinstance(x,str) or x not in ctx['candidates'] for x in verified_candidates)
        or len(set(verified_candidates))!=len(verified_candidates)):
        raise commerce.Rejected('No verified recommendation review is available.')
    by_id={ref['dish_id']:ref for ref in owned_refs}
    refs=[by_id[item] for item in verified_candidates]
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not _available(db) or not approval_workflow_fences._bearer_current(db,uid,sha256(token.encode()).hexdigest()):
            raise commerce.Rejected('Recommendation review is unavailable.')
        row=db.execute('SELECT checkpoint_revision FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=?',(request_id,uid)).fetchone()
        if not row:raise commerce.Rejected('Recommendation review is unavailable.')
        binding,draft,changed,unresolved=request_checkpoint._authorize_resume(db,uid,request_id,row[0])
        if (changed or unresolved or _unresolved_commerce(db,uid,stamp) or draft['revision']!=revision or draft['state']!=ctx.get('request_state')
            or ctx.get('fingerprint')!=binding.state_fingerprint or ctx.get('intent_revision')!=binding.intent_revision):
            raise commerce.Rejected('Request changed; review current choices again.')
        if binding.workflow_id and db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(binding.workflow_id,)).fetchone():
            raise commerce.Rejected('Previous workflow is unavailable or cancelled.')
        # Reject forged or ambiguous IDs even though the caller is server-only.
        indexed={};duplicates=set()
        for restaurant in commerce.catalog(db):
            for dish in restaurant['dishes']:
                if dish['id'] in indexed:duplicates.add(dish['id'])
                else:indexed[dish['id']]=restaurant['id']
        if any(ref['dish_id'] in duplicates or indexed.get(ref['dish_id'])!=ref['restaurant_id'] for ref in refs):
            raise commerce.Rejected('Recommendation review changed.')
        expiry=min(stamp+remaining,draft['expires_at']);catalog=catalog_revision.current(db)
        previous=db.execute('SELECT review_revision FROM recommendation_review_checkpoints_v1 WHERE request_id=? AND owner_id=?',(request_id,uid)).fetchone()
        next_revision=(previous[0]+1) if previous else 1
        db.execute('''INSERT INTO recommendation_review_checkpoints_v1
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(request_id) DO UPDATE SET
             owner_id=excluded.owner_id,request_revision=excluded.request_revision,
             checkpoint_revision=excluded.checkpoint_revision,review_revision=excluded.review_revision,
             candidates=excluded.candidates,state_fingerprint=excluded.state_fingerprint,
             intent_revision=excluded.intent_revision,catalog_generation=excluded.catalog_generation,
             catalog_revision=excluded.catalog_revision,recovery_epoch=excluded.recovery_epoch,
             expires_at=excluded.expires_at,created_at=excluded.created_at''',
             (request_id,uid,revision,binding.checkpoint_revision,next_revision,
              json.dumps(refs,separators=(',',':')),binding.state_fingerprint,binding.intent_revision,
              catalog['generation'],catalog['revision'],binding.recovery_epoch,expiry,stamp))
        return {'request_id':request_id,'review_revision':next_revision,'expires_at':expiry,'selection_authorized':False}


def list_owner(path,uid,*,bearer):
    """List owner references only while the bearer is currently valid."""
    from backend import approval_workflow_fences
    if type(uid) is not int or uid<1 or not isinstance(bearer,str) or not bearer:
        raise commerce.Rejected('Session unavailable.')
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN')
        if not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()):
            raise commerce.Rejected('Session unavailable.')
        if not _available(db):return []
        rows=db.execute('''SELECT r.request_id,r.review_revision,r.expires_at
          FROM recommendation_review_checkpoints_v1 r JOIN request_checkpoints_v1 c
             ON c.request_id=r.request_id AND c.owner_id=r.owner_id
          JOIN commerce_requests q ON q.request_id=r.request_id AND q.user_id=r.owner_id
          WHERE r.owner_id=? AND r.expires_at>? AND q.status='active' AND q.expires_at>?
            AND r.request_revision=q.revision AND r.checkpoint_revision=c.checkpoint_revision
          ORDER BY r.created_at DESC LIMIT 64''',(uid,time.time(),time.time())).fetchall()
        return [{'request_id':r[0],'review_revision':r[1],'expires_at':r[2]} for r in rows]


def resume(path,uid,request_id,expected_review_revision,*,bearer,session,authority,now=None):
    """Recheck saved references; never restore a model, selection or order grant."""
    from backend import approval_workflow_fences, recommendation_assurance, workflow_lease
    stamp=time.time() if now is None else now
    if (type(uid) is not int or uid<1 or not isinstance(request_id,str) or not request_id
        or type(expected_review_revision) is not int or expected_review_revision<1
        or not isinstance(bearer,str) or not bearer or not isinstance(session,str) or not session
        or not isinstance(authority,tuple) or len(authority)!=3):
        raise commerce.Rejected('Recommendation review is unavailable.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        try:workflow_lease.assert_current(db,authority[0],uid,authority[1],authority[2])
        except (workflow_lease.LeaseConflict,TypeError,ValueError):raise commerce.Rejected('Execution authority unavailable.') from None
        if not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?',
                          (authority[0],uid,sha256(session.encode()).hexdigest())).fetchone():
            raise commerce.Rejected('Session unavailable.')
        if not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()) or not _available(db):
            raise commerce.Rejected('Session unavailable.')
        row=db.execute('''SELECT request_revision,checkpoint_revision,review_revision,candidates,state_fingerprint,
                     intent_revision,catalog_generation,catalog_revision,recovery_epoch,expires_at
                FROM recommendation_review_checkpoints_v1 WHERE request_id=? AND owner_id=?''',(request_id,uid)).fetchone()
        if not row or row[2]!=expected_review_revision or stamp>=row[9]:
            raise commerce.Rejected('Recommendation review changed or expired.')
        binding,draft,changed,unresolved=request_checkpoint._authorize_resume(db,uid,request_id,row[1])
        if (changed or unresolved or _unresolved_commerce(db,uid,stamp) or draft['revision']!=row[0] or binding.state_fingerprint!=row[4]
            or binding.intent_revision!=row[5] or binding.catalog_generation!=row[6]
            or binding.catalog_revision!=row[7] or binding.recovery_epoch!=row[8]):
            raise commerce.Rejected('Account, cart or menu changed; search again.')
        if binding.workflow_id and db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(binding.workflow_id,)).fetchone():
            raise commerce.Rejected('Previous workflow is unavailable or cancelled.')
        try:
            refs=json.loads(row[3]);refs=_refs({'candidates':[x['dish_id'] for x in refs],
                              'restaurant_ids':{x['dish_id']:x['restaurant_id'] for x in refs}})
            state=request_intelligence.RequestState.model_validate(draft['state'])
            requirements=request_intelligence.continuation_from_state(state)
        except (TypeError,ValueError,KeyError):raise commerce.Rejected('Saved review evidence is invalid.') from None
        updated=db.execute('''UPDATE recommendation_review_checkpoints_v1 SET review_revision=review_revision+1
                    WHERE request_id=? AND owner_id=? AND review_revision=?''',(request_id,uid,row[2])).rowcount
        if updated!=1:raise commerce.Rejected('Recommendation review changed.')
        remaining=min(row[9]-stamp,MAX_REVIEW_SECONDS)
        context={'id':secrets.token_urlsafe(24),'owner':uid,'created':time.monotonic(),
                 'expires':time.monotonic()+remaining,'fingerprint':row[4],
                 'intent_revision':row[5],'cart_version':binding.cart_version,
                 'candidates':[x['dish_id'] for x in refs],
                 'restaurant_ids':{x['dish_id']:x['restaurant_id'] for x in refs},
                 'requirements':requirements.model_dump(),'request_state':state.model_dump(),
                 'request_id':request_id,'draft_revision':row[0],
                 'clarification_id':secrets.token_urlsafe(24),'request_revision':1,
                 'requirements_saved':False,'read_only':True,'coverage':'UNKNOWN'}
    # Re-open a read transaction in the existing independent verifier. It
    # rechecks the fingerprint and draft after the above write lock was released.
    temporary={'uid':uid,'recommendation_context':context,'recommendation_request_revision':1}
    evidence=recommendation_assurance.verify(path,temporary,{'context_id':context['id'],
                'candidate_ids':context['candidates'],'quantity':requirements.quantity})
    if evidence.get('status')!='OK':raise commerce.Rejected('Recommendation review changed; search again.')
    # The temporary context is not installed into the customer's session.
    evidence.pop('context_id',None)
    return {**evidence,'review_revision':row[2]+1,'resumed_review':True,
            'read_only':True,'selection_authorized':False,'prior_approval_restored':False,
            'requires_fresh_review':True}
