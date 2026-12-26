"""Ordered, fenced local projection of committed simulated order events.

SQLite triggers capture placements and cancellations in the same transaction
as the authoritative order. This worker never dispatches to a merchant or an
external consumer. The separate existing group outbox remains compatible; its
projection and this local lifecycle projection are independent consumers.
"""
from contextlib import closing
import argparse
import json
import math
import secrets
import time
from backend.dev_api import connect

MAX_ATTEMPTS = 8
MAX_LEASE = 300


class Conflict(Exception):
    pass


def _worker(worker):
    if not isinstance(worker,str) or not 1<=len(worker)<=128:
        raise ValueError('Invalid worker identity.')


def _binding(db):
    return json.dumps(getattr(db,'recovery_binding',None),sort_keys=True,separators=(',',':'))


def claim(path,worker,*,now=None,lease_seconds=30):
    """Claim at most one event, never overtaking a prior order event."""
    _worker(worker)
    if type(lease_seconds) not in (int,float) or not math.isfinite(lease_seconds) or not 1<=lease_seconds<=MAX_LEASE:
        raise ValueError('Invalid lease duration.')
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('''SELECT e.event_id,e.fence,e.attempts FROM order_lifecycle_outbox_v1 e
          WHERE ((e.state='PENDING') OR (e.state='RETRY' AND e.next_attempt<=?)
                 OR (e.state='CLAIMED' AND e.lease_until<=?))
            AND NOT EXISTS (SELECT 1 FROM order_lifecycle_outbox_v1 p
                            WHERE p.order_id=e.order_id AND p.sequence<e.sequence AND p.state!='DONE')
          ORDER BY e.created_at,e.order_id,e.sequence LIMIT 1''',(now,now)).fetchone()
        if not row:return None
        event,fence,attempts=row
        if attempts>=MAX_ATTEMPTS:
            db.execute("UPDATE order_lifecycle_outbox_v1 SET state='DEAD',worker=NULL,lease_until=NULL,last_error='LEASE_OR_DELIVERY_LIMIT' WHERE event_id=?",(event,))
            return None
        fence+=1;attempts+=1
        db.execute("UPDATE order_lifecycle_outbox_v1 SET state='CLAIMED',worker=?,fence=?,lease_until=?,recovery_binding=?,attempts=?,last_error=NULL WHERE event_id=?",
                   (worker,fence,now+lease_seconds,_binding(db),attempts,event))
        return {'event_id':event,'worker':worker,'fence':fence,'attempt':attempts,'lease_until':now+lease_seconds}


def _authorized(db,event,worker,fence,now):
    row=db.execute('''SELECT e.order_id,e.user_id,e.sequence,e.kind,e.schema_version,e.attempts,o.cancelled_at
      FROM order_lifecycle_outbox_v1 e JOIN orders o ON o.id=e.order_id AND o.user_id=e.user_id
      WHERE e.event_id=? AND e.state='CLAIMED' AND e.worker=? AND e.fence=? AND e.lease_until>?
        AND e.recovery_binding=? AND NOT EXISTS (SELECT 1 FROM order_lifecycle_outbox_v1 p
             WHERE p.order_id=e.order_id AND p.sequence<e.sequence AND p.state!='DONE')''',
      (event,worker,fence,now,_binding(db))).fetchone()
    if not row:raise Conflict('Claim expired or ownership changed.')
    if (row[2],row[3],row[4]) not in ((1,'PLACED',1),(2,'CANCELLED',1)) or (row[2]==2 and row[6] is None):
        raise Conflict('Order event needs reconciliation.')
    return row


def deliver_local(path,event,worker,fence,*,now=None):
    """Idempotently record a local effect under the current claim fence."""
    _worker(worker);now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');order,uid,sequence,kind,version,_,cancelled=_authorized(db,event,worker,fence,now)
        old=db.execute('SELECT order_id,sequence,kind,schema_version FROM order_lifecycle_events_v1 WHERE event_id=?',(event,)).fetchone()
        if old and tuple(old)!=(order,sequence,kind,version):raise Conflict('Conflicting event evidence.')
        projection=db.execute('SELECT last_sequence,state FROM order_lifecycle_projection_v1 WHERE order_id=?',(order,)).fetchone()
        if projection and (projection[0]>sequence or (projection[0]!=sequence and projection[0]!=sequence-1)):
            raise Conflict('Order projection sequence changed.')
        # Once cancellation is committed in the authoritative row, even a
        # delayed placement cannot make the local projection appear active.
        state='CANCELLED' if cancelled is not None else 'PLACED'
        if projection and projection[1]=='CANCELLED' and state!='CANCELLED':raise Conflict('Terminal state cannot regress.')
        if not old:db.execute('INSERT INTO order_lifecycle_events_v1 VALUES(?,?,?,?,?,?)',(event,order,sequence,kind,version,now))
        if projection is None:
            if sequence!=1:raise Conflict('Placement evidence missing.')
            db.execute('INSERT INTO order_lifecycle_projection_v1 VALUES(?,?,?,?)',(order,sequence,state,now))
        elif projection[0]<sequence:
            db.execute('UPDATE order_lifecycle_projection_v1 SET last_sequence=?,state=?,updated_at=? WHERE order_id=?',(sequence,state,now,order))
        elif projection[1]!=state:
            # An order may have been cancelled after this projection was first
            # applied but before a lost acknowledgment was recovered.
            db.execute('UPDATE order_lifecycle_projection_v1 SET state=?,updated_at=? WHERE order_id=?',(state,now,order))
        return {'event_id':event,'order_id':order,'sequence':sequence,'replayed':bool(old)}


def acknowledge(path,event,worker,fence,*,now=None):
    _worker(worker);now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');order,uid,sequence,kind,version,_,cancelled=_authorized(db,event,worker,fence,now)
        if not db.execute('''SELECT 1 FROM order_lifecycle_events_v1 v JOIN order_lifecycle_projection_v1 p ON p.order_id=v.order_id
            WHERE v.event_id=? AND v.order_id=? AND v.sequence=? AND v.kind=? AND v.schema_version=? AND p.last_sequence=?
            AND (? IS NULL OR p.state='CANCELLED')''',(event,order,sequence,kind,version,sequence,cancelled)).fetchone():
            raise Conflict('Local consumer evidence missing or stale.')
        from backend.order_evidence_export import verify_for_ack
        verify_for_ack(db,event)
        db.execute("UPDATE order_lifecycle_outbox_v1 SET state='DONE',worker=NULL,lease_until=NULL,acknowledged_at=? WHERE event_id=?",(now,event))
        return {'event_id':event,'status':'DONE'}


def defer(path,event,worker,fence,*,now=None):
    _worker(worker);now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');*_,attempts,cancelled=_authorized(db,event,worker,fence,now)
        delay=min(300,2**min(attempts,8));dead=attempts>=MAX_ATTEMPTS
        db.execute("UPDATE order_lifecycle_outbox_v1 SET state=?,worker=NULL,lease_until=NULL,next_attempt=?,last_error='LOCAL_DELIVERY_FAILED' WHERE event_id=?",
                   ('DEAD' if dead else 'RETRY',now+delay,event))
        return {'event_id':event,'status':'DEAD' if dead else 'RETRY','next_attempt':now+delay}


def status_in_transaction(db,uid,order_id):
    """Owner or current group participant state; not external delivery."""
    order=db.execute('SELECT cancelled_at FROM orders WHERE id=? AND user_id=?',(order_id,uid)).fetchone()
    if not order and db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('group_order_members_v1','collaborative_members_v1')").fetchone()[0]==2:
        order=db.execute('''SELECT o.cancelled_at FROM orders o JOIN group_order_members_v1 gm ON gm.order_id=o.id
          JOIN collaborative_members_v1 m ON m.group_id=gm.group_id AND m.user_id=gm.user_id
          WHERE o.id=? AND gm.user_id=?''',(order_id,uid)).fetchone()
    if not order:return {'status':'unknown'}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_lifecycle_outbox_v1'").fetchone():return {'status':'unknown'}
    rows=db.execute('''SELECT e.state,e.sequence,e.kind,e.schema_version,v.order_id,v.sequence,v.kind,v.schema_version
      FROM order_lifecycle_outbox_v1 e LEFT JOIN order_lifecycle_events_v1 v ON v.event_id=e.event_id
      WHERE e.order_id=? ORDER BY e.sequence''',(order_id,)).fetchall()
    expected=2 if order[0] is not None else 1
    if len(rows)!=expected or any(row[1]!=i+1 or row[2]!=('PLACED' if i==0 else 'CANCELLED') or row[3]!=1 for i,row in enumerate(rows)):
        return {'status':'unknown'}
    if any(row[0]=='DEAD' for row in rows):return {'status':'intervention_required'}
    if not all(row[0]=='DONE' for row in rows):return {'status':'pending'}
    if any((row[4],row[5],row[6],row[7])!=(order_id,row[1],row[2],row[3]) for row in rows):return {'status':'unknown'}
    projection=db.execute('SELECT last_sequence,state FROM order_lifecycle_projection_v1 WHERE order_id=?',(order_id,)).fetchone()
    if projection!=(expected,'CANCELLED' if expected==2 else 'PLACED'):return {'status':'unknown'}
    return {'status':'recorded'}


def customer_status(path,uid,order_id,*,bearer_digest=None):
    with closing(connect(path,mode='ro')) as db:
        from backend import collaborative_groups as groups
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        return status_in_transaction(db,uid,order_id)


def _run_once(path,worker=None):
    worker=worker or secrets.token_urlsafe(18)
    # Service one cart export and one order event per iteration so sustained
    # order traffic cannot starve the cart evidence queue (or vice versa).
    from backend.cart_reconstruction_evidence import run_once as cart_evidence_run_once
    cart_result=cart_evidence_run_once(path,worker)
    lease=claim(path,worker)
    if not lease:return cart_result
    try:
        deliver_local(path,lease['event_id'],worker,lease['fence'])
        from backend.order_evidence_export import export_claimed
        export_claimed(path,lease['event_id'],worker,lease['fence'])
        result=acknowledge(path,lease['event_id'],worker,lease['fence'])
    except Conflict:
        result={'event_id':lease['event_id'],'status':'UNKNOWN'}
    except Exception:
        try:result=defer(path,lease['event_id'],worker,lease['fence'])
        except Exception:result={'event_id':lease['event_id'],'status':'UNKNOWN'}
    if cart_result['status']!='IDLE':result['cart_evidence_status']=cart_result['status']
    return result


def run_once(path,worker=None):
    """Run one bounded iteration with privacy-safe optional instrumentation."""
    from backend import runtime_observability
    started=time.monotonic_ns();outcome='unknown'
    try:
        with runtime_observability.lifecycle_span('order_outbox'):
            result=_run_once(path,worker)
        outcome={'IDLE':'idle','DONE':'success','RETRY':'retry','DEAD':'intervention',
                 'UNKNOWN':'unknown'}.get(result.get('status'),'unknown')
        return result
    finally:
        try:runtime_observability.observe_lifecycle('order_outbox',outcome,time.monotonic_ns()-started)
        except Exception:pass


def diagnostics(path):
    """Trusted operator aggregate: no request contents or account identifiers."""
    with closing(connect(path,mode='ro')) as db:
        counts=dict(db.execute('SELECT state,count(*) FROM order_lifecycle_outbox_v1 GROUP BY state').fetchall())
        blocked=db.execute('''SELECT count(*) FROM order_lifecycle_outbox_v1 e
          WHERE e.state IN ('PENDING','RETRY','CLAIMED') AND EXISTS (
            SELECT 1 FROM order_lifecycle_outbox_v1 p
            WHERE p.order_id=e.order_id AND p.sequence<e.sequence AND p.state!='DONE')''').fetchone()[0]
        missing=db.execute('''SELECT count(*) FROM order_lifecycle_outbox_v1 e
          LEFT JOIN order_lifecycle_events_v1 v ON v.event_id=e.event_id
          WHERE e.state='DONE' AND (v.event_id IS NULL OR v.order_id!=e.order_id
            OR v.sequence!=e.sequence OR v.kind!=e.kind OR v.schema_version!=e.schema_version)''').fetchone()[0]
        return {'states':{key:counts.get(key,0) for key in ('PENDING','CLAIMED','RETRY','DONE','DEAD')},
                'blocked_by_prior_event':blocked,'acknowledged_missing_evidence':missing,
                'scope':'LOCAL_SQLITE_SIMULATED_COMMERCE'}


def main():
    parser=argparse.ArgumentParser(description='Project local simulated order lifecycle events')
    parser.add_argument('--database',required=True);parser.add_argument('--watch',action='store_true')
    parser.add_argument('--diagnostics',action='store_true',help='Print local aggregate state and exit')
    parser.add_argument('--enable-evidence',action='store_true',help='Enable required order evidence export; trusted local operator only')
    parser.add_argument('--enable-cart-evidence',action='store_true',help='Enable cart evidence for an enrolled recovery backup')
    parser.add_argument('--cart-evidence-backup',help='Absolute path to the existing verified backup')
    parser.add_argument('--evidence-directory',help='Existing private mode-0700 destination directory')
    parser.add_argument('--failure-domain',help='Operator-declared destination failure-domain label')
    parser.add_argument('--interval',type=float,default=2)
    args=parser.parse_args()
    if not math.isfinite(args.interval) or not 1<=args.interval<=60:parser.error('interval must be 1 to 60 seconds')
    if args.enable_evidence:
        if args.watch or args.diagnostics or args.enable_cart_evidence or args.cart_evidence_backup or not args.evidence_directory or not args.failure_domain:
            parser.error('enable-evidence requires evidence-directory and failure-domain, without watch or diagnostics')
        from backend.order_evidence_export import configure
        print(json.dumps(configure(args.database,args.evidence_directory,args.failure_domain),sort_keys=True));return
    if args.evidence_directory or args.failure_domain:parser.error('evidence options require enable-evidence')
    if args.enable_cart_evidence:
        if args.watch or args.diagnostics or not args.cart_evidence_backup:
            parser.error('enable-cart-evidence requires cart-evidence-backup without watch or diagnostics')
        from backend.cart_reconstruction_evidence import enable
        print(json.dumps(enable(args.database,args.cart_evidence_backup),sort_keys=True));return
    if args.cart_evidence_backup:parser.error('cart-evidence-backup requires enable-cart-evidence')
    if args.diagnostics:
        if args.watch:parser.error('diagnostics cannot be combined with watch')
        print(json.dumps(diagnostics(args.database),sort_keys=True));return
    worker=secrets.token_urlsafe(18)
    try:
        while True:
            status=run_once(args.database,worker)['status']
            if status!='IDLE' or not args.watch:print(status,flush=True)
            if not args.watch:break
            time.sleep(args.interval)
    except KeyboardInterrupt:pass


if __name__=='__main__':main()
