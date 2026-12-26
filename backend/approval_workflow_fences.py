"""Internal, owner-bound lease handoff for separately approved operations.

The raw worker, session, approval and bearer are never passed to a model or
stored here. Bind is called only from authenticated approval reservation. A
bound operation cannot fall back to the independent MCP path if its lease has
expired or been replaced. This is local SQLite fencing, not external exactly
once, durable conversation continuation, or proof of noncommit.
"""
from contextlib import closing
from hashlib import sha256
import secrets
import time
from backend import durable_provider_attempts, recovery_admission, workflow_lease

class FenceConflict(ValueError):pass


def start(path,uid,session_secret):
    """Start a distinct short-lived execution for a user-approved dispatch."""
    if type(uid) is not int or uid<1 or not isinstance(session_secret,str) or not session_secret:
        raise FenceConflict('Approval session unavailable')
    with closing(recovery_admission.connect(path,mode='ro')) as db:
        binding=getattr(db,'recovery_binding',None)
    workflow=secrets.token_urlsafe(24);worker=secrets.token_urlsafe(24)
    durable_provider_attempts.create(path,workflow,uid,session_secret,binding,time.time()+120,1,None)
    fence=workflow_lease.acquire(path,workflow,uid,session_secret,binding,worker,seconds=120)
    return workflow,sha256(worker.encode()).hexdigest(),fence


def _bearer_current(db,uid,bearer_digest):
    return db.execute('SELECT 1 FROM tokens t LEFT JOIN accounts a ON a.user_id=t.user_id LEFT JOIN account_sessions s ON s.token_hash=t.token_hash WHERE t.user_id=? AND t.token_hash=? AND (a.user_id IS NULL OR s.expires_at>?)', (uid,bearer_digest,time.time())).fetchone() is not None


def bind(db,uid,kind,operation_hash,bearer_digest,authority,session_secret):
    if kind not in ('proposal','checkout') or not isinstance(authority,tuple) or len(authority)!=3 or not isinstance(session_secret,str) or not session_secret:
        raise FenceConflict('Invalid approval authority')
    workflow,worker_digest,fence=authority
    try:workflow_lease.assert_current(db,workflow,uid,worker_digest,fence)
    except (workflow_lease.LeaseConflict,TypeError,ValueError):raise FenceConflict('Approval authority unavailable') from None
    if not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?', (workflow,uid,sha256(session_secret.encode()).hexdigest())).fetchone():
        raise FenceConflict('Approval session unavailable')
    if not _bearer_current(db,uid,bearer_digest):
        raise FenceConflict('Approval session unavailable')
    previous=db.execute('SELECT workflow_id,worker_digest,fence,bearer_digest FROM approval_workflow_fences_v1 WHERE user_id=? AND operation_kind=? AND operation_hash=?',(uid,kind,operation_hash)).fetchone()
    if previous and previous != (workflow,worker_digest,fence,bearer_digest):raise FenceConflict('Approval already bound')
    if not previous:db.execute('INSERT INTO approval_workflow_fences_v1 VALUES(?,?,?,?,?,?,?)',(uid,kind,operation_hash,workflow,worker_digest,fence,bearer_digest))


def validate(db,uid,kind,operation_hash,provided=None):
    row=db.execute('SELECT workflow_id,worker_digest,fence,bearer_digest FROM approval_workflow_fences_v1 WHERE user_id=? AND operation_kind=? AND operation_hash=?',(uid,kind,operation_hash)).fetchone()
    authority=tuple(row[:3]) if row else provided
    if row and provided is not None and tuple(provided)!=authority:raise FenceConflict('Approval authority unavailable')
    if row and not _bearer_current(db,uid,row[3]):
        raise FenceConflict('Approval session unavailable')
    if authority is not None:
        try:workflow_lease.assert_current(db,authority[0],uid,authority[1],authority[2])
        except (workflow_lease.LeaseConflict,TypeError,ValueError,IndexError):raise FenceConflict('Approval authority unavailable') from None
    return authority
