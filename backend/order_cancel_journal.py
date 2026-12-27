"""Fenced, identified simulated-order cancellation; no external effects.

Preparation and admission are not proof of dispatch. Reconciliation serializes
with the actual cancellation transaction and never replays a request.
"""
from contextlib import closing
from hashlib import sha256
import json
import time
from backend import approval_workflow_fences, cart_lifecycle, commerce, workflow_lease
from backend.dev_api import connect

Conflict=cart_lifecycle.Conflict


def _binding(db):
    value=getattr(db,'recovery_binding',None)
    return json.dumps(value,sort_keys=True,separators=(',',':')) if value is not None else None


def _fingerprint(workflow,order_id):
    cart_lifecycle.identity(workflow)
    if not isinstance(order_id,str) or not 1<=len(order_id)<=120:raise Conflict('Invalid cancellation.')
    return sha256(json.dumps({'version':1,'workflow':workflow,'order_id':order_id},sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _authority(db,uid,workflow,worker,fence,bearer):
    try:
        workflow_lease.assert_current(db,workflow,uid,worker,fence)
        if not approval_workflow_fences._bearer_current(db,uid,bearer):raise Conflict('Cancellation session unavailable.')
    except workflow_lease.LeaseConflict:raise Conflict('Cancellation authority unavailable.') from None


def prepare(path,uid,operation_id,workflow,order_id,session_secret,bearer_token,lease):
    cart_lifecycle.identity(operation_id);digest=_fingerprint(workflow,order_id)
    if not isinstance(session_secret,str) or not session_secret or not isinstance(bearer_token,str) or not bearer_token or not isinstance(lease,tuple) or len(lease)!=2:raise Conflict('Cancellation authority unavailable.')
    worker,fence=lease;bearer=sha256(bearer_token.encode()).hexdigest()
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        _authority(db,uid,workflow,worker,fence,bearer)
        if not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?',(workflow,uid,sha256(session_secret.encode()).hexdigest())).fetchone():raise Conflict('Cancellation session unavailable.')
        existing=db.execute('SELECT request_hash,state FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if existing:
            if existing[0]!=digest:raise Conflict('Operation identity conflicts with an earlier request.')
            return existing[1]
        if db.execute("SELECT 1 FROM order_cancellation_operations_v1 WHERE user_id=? AND order_id=? AND state IN ('PREPARED','DISPATCH_PENDING')",(uid,order_id)).fetchone():raise Conflict('An earlier cancellation requires recovery.')
        row=db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(order_id,uid)).fetchone()
        if not row or commerce.order_status_in_transaction(db,row,time.time())['state']!='PLACED':raise Conflict('Order cannot be cancelled.')
        now=time.time();db.execute('INSERT INTO order_cancellation_operations_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(uid,operation_id,workflow,order_id,digest,_binding(db),worker,fence,bearer,'PREPARED',None,now,now))
        return 'PREPARED'


def dispatch(path,uid,operation_id):
    cart_lifecycle.identity(operation_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT workflow_id,recovery_binding,worker_digest,fence,bearer_digest,state FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if not row or row[1]!=_binding(db) or row[5] not in ('PREPARED','DISPATCH_PENDING'):raise Conflict('Cancellation cannot be dispatched.')
        _authority(db,uid,row[0],row[2],row[3],row[4])
        db.execute("UPDATE order_cancellation_operations_v1 SET state='DISPATCH_PENDING',updated_at=? WHERE user_id=? AND operation_id=?",(time.time(),uid,operation_id))


def apply(path,uid,operation_id,workflow,order_id,*,bearer_digest=None):
    from backend import checkout_decision_evidence
    cart_lifecycle.identity(operation_id);digest=_fingerprint(workflow,order_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        row=db.execute('SELECT request_hash,recovery_binding,worker_digest,fence,bearer_digest,state,cancelled_at FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if not row or row[0]!=digest or row[1]!=_binding(db):raise Conflict('Cancellation identity unavailable or stale.')
        order=db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(order_id,uid)).fetchone()
        if not order:raise Conflict('Order unavailable.')
        if row[5]=='COMMITTED':
            if row[6] is None or order[3]!=row[6]:raise Conflict('Cancellation outcome requires reconciliation.')
            return {**commerce.order_status_in_transaction(db,order,time.time()),
                    'decision_evidence':checkout_decision_evidence.inspect(db,uid,order_id),
                    'operation':{'id':operation_id,'status':'COMMITTED','replayed':True}}
        if row[5]!='DISPATCH_PENDING':raise Conflict('Cancellation is not dispatchable.')
        _authority(db,uid,workflow,row[2],row[3],row[4]);now=time.time()
        if commerce.order_status_in_transaction(db,order,now)['state']!='PLACED':raise Conflict('Order cannot be cancelled.')
        if db.execute('UPDATE orders SET cancelled_at=? WHERE id=? AND user_id=? AND cancelled_at IS NULL',(now,order_id,uid)).rowcount!=1:raise Conflict('Order changed.')
        db.execute("UPDATE order_cancellation_operations_v1 SET state='COMMITTED',cancelled_at=?,updated_at=? WHERE user_id=? AND operation_id=?",(now,now,uid,operation_id))
        from backend import cancellation_reconstruction_evidence
        cancellation_reconstruction_evidence.capture(db,uid,operation_id,workflow,order_id,order,now)
        return {**commerce.order_status_in_transaction(db,(order[0],order[1],order[2],now),now),
                'decision_evidence':checkout_decision_evidence.inspect(db,uid,order_id),
                'operation':{'id':operation_id,'status':'COMMITTED','replayed':False}}


def reconcile(path,uid,operation_id):
    cart_lifecycle.identity(operation_id)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT state,recovery_binding,order_id,cancelled_at FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if not row or row[1]!=_binding(db):return {'status':'UNKNOWN'}
        if row[0]=='COMMITTED':
            order=db.execute('SELECT cancelled_at FROM orders WHERE id=? AND user_id=?',(row[2],uid)).fetchone()
            if not order or row[3] is None or order[0]!=row[3]:return {'status':'UNKNOWN'}
            return {'status':'COMMITTED','operation_id':operation_id,'order_id':row[2]}
        if row[0] in ('PREPARED','DISPATCH_PENDING','NOT_COMMITTED'):
            db.execute("UPDATE order_cancellation_operations_v1 SET state='NOT_COMMITTED',updated_at=? WHERE user_id=? AND operation_id=?",(time.time(),uid,operation_id))
            return {'status':'NOT_COMMITTED','operation_id':operation_id,'order_id':row[2]}
        return {'status':'UNKNOWN'}


def list_recent(path,uid,*,limit=50):
    """Owner-only identities for restart inspection; this never dispatches."""
    if type(uid) is not int or uid<1 or type(limit) is not int or not 1<=limit<=100:raise Conflict('Invalid recovery scope.')
    with closing(connect(path,mode='ro')) as db:
        current=_binding(db)
        rows=db.execute('''SELECT a.operation_id,a.order_id,a.state,a.recovery_binding,a.cancelled_at,o.cancelled_at
            FROM order_cancellation_operations_v1 a LEFT JOIN orders o ON o.id=a.order_id AND o.user_id=a.user_id
            WHERE a.user_id=? ORDER BY a.created_at DESC,a.operation_id DESC LIMIT ?''',(uid,limit+1)).fetchall()
        output=[]
        for operation,order,state,binding,recorded,actual in rows[:limit]:
            if binding!=current or state=='COMMITTED' and (recorded is None or actual!=recorded):state='UNKNOWN'
            output.append({'operation_id':operation,'order_id':order,'state':state})
        return {'operations':output,'has_more':len(rows)>limit}
