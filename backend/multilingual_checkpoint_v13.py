"""Durable references to customer-reviewed multilingual search drafts.

The accepted canonical request is stored by the existing request store. This
module stores no provider text, prompt, credential, selection or approval.
Resumption uses a fresh authenticated lease and never replays provider calls.
"""
from contextlib import closing
from hashlib import sha256
import time
from backend import commerce, request_checkpoint, request_intelligence
from backend.dev_api import connect


def record(db,uid,request_id,workflow_id,session,stamp,expiry):
    """Called only within the request-edit transaction after customer review."""
    if not db.in_transaction or not isinstance(workflow_id,str) or not isinstance(session,str) or not session:
        raise commerce.Rejected('Reviewed interpretation unavailable.')
    row=db.execute('''SELECT state FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?''',
                   (workflow_id,uid,sha256(session.encode()).hexdigest())).fetchone()
    if not row or row[0] not in ('FINISHED','INTERRUPTED') or db.execute(
            'SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(workflow_id,)).fetchone():
        raise commerce.Rejected('Interpretation workflow unavailable.')
    checkpoint=db.execute('SELECT request_revision,checkpoint_revision FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=?',
                          (request_id,uid)).fetchone()
    if not checkpoint:raise commerce.Rejected('Saved request unavailable.')
    prior=db.execute('SELECT review_revision FROM multilingual_review_checkpoints_v1 WHERE request_id=? AND owner_id=?',
                     (request_id,uid)).fetchone()
    revision=prior[0]+1 if prior else 1
    db.execute('''INSERT INTO multilingual_review_checkpoints_v1 VALUES(?,?,?,?,?,?,?,?)
      ON CONFLICT(request_id) DO UPDATE SET owner_id=excluded.owner_id,request_revision=excluded.request_revision,
      checkpoint_revision=excluded.checkpoint_revision,review_revision=excluded.review_revision,
      interpretation_workflow_id=excluded.interpretation_workflow_id,created_at=excluded.created_at,expires_at=excluded.expires_at''',
      (request_id,uid,checkpoint[0],checkpoint[1],revision,workflow_id,stamp,min(expiry,stamp+300)))
    return revision


def list_owner(path,uid,*,bearer):
    from backend import approval_workflow_fences
    if type(uid) is not int or uid<1 or not isinstance(bearer,str) or not bearer:
        raise commerce.Rejected('Session unavailable.')
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN')
        if not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()):
            raise commerce.Rejected('Session unavailable.')
        now=time.time()
        rows=db.execute('''SELECT m.request_id,m.review_revision,m.expires_at FROM multilingual_review_checkpoints_v1 m
          JOIN request_checkpoints_v1 c ON c.request_id=m.request_id AND c.owner_id=m.owner_id
          JOIN commerce_requests r ON r.request_id=m.request_id AND r.user_id=m.owner_id
          WHERE m.owner_id=? AND m.expires_at>? AND r.expires_at>? AND r.status='active'
            AND m.request_revision=r.revision AND m.checkpoint_revision=c.checkpoint_revision
          ORDER BY m.created_at DESC LIMIT 64''',(uid,now,now)).fetchall()
        return [{'request_id':x[0],'review_revision':x[1],'expires_at':x[2]} for x in rows]


def resume(path,uid,request_id,revision,*,bearer,session,authority):
    """Revalidate an accepted draft under a fresh lease; no decision authority."""
    from backend import approval_workflow_fences,recommendation_checkpoint,workflow_lease
    if (type(uid) is not int or uid<1 or type(revision) is not int or revision<1 or
        not isinstance(request_id,str) or not isinstance(session,str) or not session or
        not isinstance(bearer,str) or not bearer or not isinstance(authority,tuple) or len(authority)!=3):
        raise commerce.Rejected('Saved interpretation unavailable.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        try:workflow_lease.assert_current(db,authority[0],uid,authority[1],authority[2])
        except (workflow_lease.LeaseConflict,TypeError,ValueError):raise commerce.Rejected('Execution authority unavailable.') from None
        if not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?',
                          (authority[0],uid,sha256(session.encode()).hexdigest())).fetchone():
            raise commerce.Rejected('Session unavailable.')
        if not approval_workflow_fences._bearer_current(db,uid,sha256(bearer.encode()).hexdigest()):
            raise commerce.Rejected('Session unavailable.')
        row=db.execute('''SELECT request_revision,checkpoint_revision,review_revision,interpretation_workflow_id,expires_at
          FROM multilingual_review_checkpoints_v1 WHERE request_id=? AND owner_id=?''',(request_id,uid)).fetchone()
        if not row or row[2]!=revision or time.time()>=row[4]:raise commerce.Rejected('Saved interpretation expired or changed.')
        binding,draft,changed,unresolved=request_checkpoint._authorize_resume(db,uid,request_id,row[1])
        prior=db.execute('SELECT state FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=?',(row[3],uid)).fetchone()
        if (changed or unresolved or draft['revision']!=row[0] or not prior or prior[0]!='FINISHED' or
            db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(row[3],)).fetchone() or
            db.execute("SELECT 1 FROM provider_attempts_v1 WHERE workflow_id=? AND state!='REPORTED' LIMIT 1",(row[3],)).fetchone() or
            recommendation_checkpoint._unresolved_commerce(db,uid,time.time())):
            raise commerce.Rejected('Account, request or prior execution needs review.')
        state=request_intelligence.RequestState.model_validate(draft['state'])
        db.execute('SAVEPOINT multilingual_review_policy')
        try:
            user=commerce.profile(db,uid);conf=commerce.settings(db,uid)
            composition=request_intelligence.compose(user,conf,state)
        finally:
            db.execute('ROLLBACK TO multilingual_review_policy');db.execute('RELEASE multilingual_review_policy')
        if composition['status']=='REJECTED':raise commerce.Rejected('Current requirements conflict.')
        changed_rows=db.execute('''UPDATE multilingual_review_checkpoints_v1 SET review_revision=review_revision+1
          WHERE request_id=? AND owner_id=? AND review_revision=?''',(request_id,uid,revision)).rowcount
        if changed_rows!=1:raise commerce.Rejected('Saved interpretation changed.')
        return {'request_id':request_id,'review_revision':revision+1,'state':state.model_dump(),
                'composition':composition,'read_only':True,'requires_fresh_review':True,
                'selection_authorized':False,'prior_approval_restored':False,'cart_changed':False}
