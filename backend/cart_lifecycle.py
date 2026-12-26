"""Owner-scoped cart-add dispatch fence for the single shared SQLite authority.

A pending addition can be resolved noncommitted only while holding the same
SQLite write lock as the mutation, and only because future dispatch of that
identity checks the terminal state under that lock. This is not distributed
atomicity or evidence about an external merchant.
"""
from contextlib import closing
from hashlib import sha256
import json
import re
import time
from backend.dev_api import connect

class Conflict(Exception):pass


def identity(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',value):raise Conflict('Invalid operation identity.')
    return value


def fingerprint(workflow_id,dish_id,quantity,version):
    return sha256(json.dumps({'version':1,'workflow_id':workflow_id,'dish_id':dish_id,
        'quantity':quantity,'expected_cart_version':version},sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()


def setup(db):
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    db.execute('''CREATE TABLE IF NOT EXISTS cart_dispatch_v1 (
        user_id INTEGER NOT NULL REFERENCES users(id), operation_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL, request_hash TEXT NOT NULL, expected_version INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('PREPARED','DISPATCH_PENDING','COMMITTED_PENDING_ACK','COMMITTED','NOT_COMMITTED')),
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
        PRIMARY KEY(user_id,operation_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS cart_dispatch_recovery_v1 (
        user_id INTEGER NOT NULL, operation_id TEXT NOT NULL, binding TEXT NOT NULL,
        PRIMARY KEY(user_id,operation_id))''')


def binding_matches(db, uid, operation_id):
    binding=getattr(db,'recovery_binding',None)
    if binding is None:return True  # Legacy unprotected database.
    row=db.execute('SELECT binding FROM cart_dispatch_recovery_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
    expected=json.dumps(binding,sort_keys=True,separators=(',',':'))
    return bool(row and row[0]==expected)


def workflow_binding_matches(db, uid, operation_id, workflow_id):
    """Check an identified cart addition's lease inside the caller's transaction."""
    tables=db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('workflow_leases_v1','cart_workflow_fences_v1')").fetchone()[0]
    if tables==0:return True  # Legacy database with no workflow-lease feature.
    if tables!=2:return False  # A partially migrated database must fail closed.
    binding=db.execute('SELECT workflow_id,worker_digest,fence FROM cart_workflow_fences_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
    active=db.execute('SELECT 1 FROM workflow_leases_v1 WHERE workflow_id=?',(workflow_id,)).fetchone()
    if not binding:return not active  # Legacy, non-workflow identified additions.
    if binding[0]!=workflow_id:return False
    from backend import workflow_lease
    try:workflow_lease.assert_current(db,workflow_id,uid,binding[1],binding[2]);return True
    except workflow_lease.LeaseConflict:return False


def pending(db,uid,allowed=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_dispatch_v1'").fetchone():return None
    row=db.execute("SELECT operation_id FROM cart_dispatch_v1 WHERE user_id=? AND state IN ('PREPARED','DISPATCH_PENDING','COMMITTED_PENDING_ACK') LIMIT 1",(uid,)).fetchone()
    return row[0] if row and row[0]!=allowed else None


def list_pending(path,uid,*,limit=20):
    """List owner-scoped unresolved identities without changing their outcomes.

    This exposes only the existing primary-database journal. It is not
    independent evidence after a database rollback or loss.
    """
    if type(uid) is not int or uid<1 or type(limit) is not int or not 1<=limit<=100:
        raise Conflict('Invalid recovery scope.')
    with closing(connect(path,mode='ro')) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_dispatch_v1'").fetchone():
            return {'operations':[],'has_more':False}
        rows=db.execute("SELECT operation_id,state FROM cart_dispatch_v1 WHERE user_id=? "
                        "AND state IN ('PREPARED','DISPATCH_PENDING','COMMITTED_PENDING_ACK') "
                        "ORDER BY created_at,operation_id LIMIT ?",(uid,limit+1)).fetchall()
        return {'operations':[{'operation_id':row[0],'state':row[1]} for row in rows[:limit]],
                'has_more':len(rows)>limit}


def prepare(path,uid,operation_id,workflow_id,dish_id,quantity,version,*,expected_recovery_binding=None,expected_lease=None,bearer_digest=None):
    identity(operation_id);identity(workflow_id)
    if not isinstance(dish_id,str) or not dish_id or len(dish_id)>120 or type(quantity) is not int or not 1<=quantity<=20 or type(version) is not int or version<0:
        raise Conflict('Invalid cart operation.')
    digest=fingerprint(workflow_id,dish_id,quantity,version);now=int(time.time())
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        setup(db)
        if expected_recovery_binding is not None and getattr(db,'recovery_binding',None)!=expected_recovery_binding:
            raise Conflict('Workflow recovery generation changed.')
        if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():raise Conflict('Account unavailable.')
        if pending(db,uid,operation_id):raise Conflict('Another cart operation requires recovery.')
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_edit_dispatch_v1'").fetchone() and db.execute('SELECT 1 FROM cart_edit_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone():
            raise Conflict('Operation identity conflicts with an earlier request.')
        committed=db.execute('SELECT request_hash FROM cart_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if committed:
            if committed[0]!=digest:raise Conflict('Operation identity conflicts with an earlier request.')
            return 'COMMITTED'
        from backend import contract_recovery
        try:contract_recovery.assert_clear(db,uid,allowed_cart_operation=operation_id)
        except contract_recovery.Pending as error:raise Conflict(str(error)) from None
        existing=db.execute('SELECT request_hash,state FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if existing:
            if existing[0]!=digest:raise Conflict('Operation identity conflicts with an earlier request.')
            if not binding_matches(db,uid,operation_id):raise Conflict('Operation requires recovery after an epoch change.')
            if not workflow_binding_matches(db,uid,operation_id,workflow_id):raise Conflict('Workflow lease is stale or cancelled.')
            return existing[1]
        if expected_lease is not None:
            from backend import workflow_lease
            try:workflow_lease.assert_current(db,workflow_id,uid,*expected_lease)
            except workflow_lease.LeaseConflict:raise Conflict('Workflow lease is stale or cancelled.') from None
        elif db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_leases_v1'").fetchone() and db.execute('SELECT 1 FROM workflow_leases_v1 WHERE workflow_id=?',(workflow_id,)).fetchone():
            raise Conflict('Workflow lease required.')
        if db.execute('SELECT count(*) FROM cart_dispatch_v1 WHERE user_id=?',(uid,)).fetchone()[0]>=1000:raise Conflict('Operation retention limit reached.')
        current=db.execute('SELECT version FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
        if (current[0] if current else 0)!=version:raise Conflict('Cart changed; review again.')
        db.execute('INSERT INTO cart_dispatch_v1 VALUES(?,?,?,?,?,?,?,?)',(uid,operation_id,workflow_id,digest,version,'PREPARED',now,now))
        if expected_lease is not None:
            db.execute('INSERT INTO cart_workflow_fences_v1 VALUES(?,?,?,?,?)',(uid,operation_id,workflow_id,*expected_lease))
        binding=getattr(db,'recovery_binding',None)
        if binding is not None:
            db.execute('INSERT INTO cart_dispatch_recovery_v1 VALUES(?,?,?)',(uid,operation_id,json.dumps(binding,sort_keys=True,separators=(',',':'))))
        return 'PREPARED'


def dispatch(path,uid,operation_id,*,bearer_digest=None):
    identity(operation_id)
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        setup(db)
        row=db.execute('SELECT state,workflow_id FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if not row or row[0] not in ('PREPARED','DISPATCH_PENDING') or not binding_matches(db,uid,operation_id) or not workflow_binding_matches(db,uid,operation_id,row[1]):
            raise Conflict('Operation cannot be dispatched.')
        db.execute("UPDATE cart_dispatch_v1 SET state='DISPATCH_PENDING',updated_at=? WHERE user_id=? AND operation_id=?",(int(time.time()),uid,operation_id))


def _reconcile(path,uid,operation_id,*,bearer_digest=None):
    """Atomically close a known pending identity; late dispatch is then rejected."""
    identity(operation_id)
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        setup(db)
        row=db.execute('SELECT state FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if not row:return {'status':'UNKNOWN'}
        commit=db.execute('SELECT result_version FROM cart_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if commit:
            state='COMMITTED';version=commit[0]
        elif not binding_matches(db,uid,operation_id):
            return {'status':'UNKNOWN'}
        elif row[0] in ('PREPARED','DISPATCH_PENDING','NOT_COMMITTED'):
            state='NOT_COMMITTED';version=None
        else:return {'status':'UNKNOWN'}
        db.execute('UPDATE cart_dispatch_v1 SET state=?,updated_at=? WHERE user_id=? AND operation_id=?',(state,int(time.time()),uid,operation_id))
        return {'status':state,'operation_id':operation_id,'result_cart_version':version}


def reconcile(path,uid,operation_id,*,bearer_digest=None):
    """Reconcile under transaction authority with bounded optional telemetry."""
    from backend import runtime_observability
    started=time.monotonic_ns();outcome='unknown'
    try:
        with runtime_observability.lifecycle_span('cart_reconciliation'):
            result=_reconcile(path,uid,operation_id,bearer_digest=bearer_digest)
        outcome={'COMMITTED':'committed','NOT_COMMITTED':'not_committed'}.get(result.get('status'),'unknown')
        return result
    finally:
        try:runtime_observability.observe_lifecycle('cart_reconciliation',outcome,time.monotonic_ns()-started)
        except Exception:pass
