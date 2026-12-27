"""Fenced local delivery for PostgreSQL simulated-order outbox events.

Each authoritative order event is claimed, projected and acknowledged in
separate transactions. The projection is an idempotent local consumer, not
an external merchant and not a cross-host recovery copy. A process that loses
its acknowledgment may retry after the lease expires. Transport is at least
once; external exactly-once delivery is not asserted.

Only trusted operators should run the worker; worker identity is hashed before
storage and messages contain no user profile, tokens, order snapshots or DSN.
"""
from hashlib import sha256
import argparse
import json
import math
import secrets
import time

from backend import postgres_app_storage as storage
from backend.postgres_workflow_pilot import connection, transaction

MAX_ATTEMPTS=8
MAX_LEASE_SECONDS=300

class Conflict(Exception):
    """The claim, recovery epoch or local projection is stale."""


def _worker(worker):
    if not isinstance(worker,str) or not 16<=len(worker)<=128:
        raise ValueError('Invalid worker identity.')
    return sha256(worker.encode()).hexdigest()


def _fence(fence):
    if type(fence) is not int or fence<1: raise ValueError('Invalid claim fence.')


def _event(event):
    if not isinstance(event,str) or not 1<=len(event)<=128 or '\x00' in event:
        raise ValueError('Invalid event identity.')


def _clock(db):
    return float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])


def claim(worker, *, lease_seconds=30):
    """Claim one due event with an owner/epoch-bound fencing token.

    The event row is locked before delivery state is changed. Later events for
    an order cannot pass an unacknowledged earlier event, including a dead one.
    """
    digest=_worker(worker)
    if type(lease_seconds) not in (int,float) or not math.isfinite(lease_seconds) or not 1<=lease_seconds<=MAX_LEASE_SECONDS:
        raise ValueError('Invalid lease duration.')
    dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch)
        now=_clock(db)
        rows=db.params('''SELECT e.event_id,COALESCE(d.fence,0),COALESCE(d.attempts,0),o.recovery_epoch
          FROM twiggy_app_v1.order_events e
          JOIN twiggy_app_v1.orders o ON o.id=e.order_id
          LEFT JOIN twiggy_app_v1.order_event_delivery_v1 d ON d.event_id=e.event_id
          WHERE e.state='PENDING' AND (d.event_id IS NULL OR
            (d.state='RETRY' AND d.next_attempt<=$1) OR (d.state='CLAIMED' AND d.lease_until<=$1))
          AND NOT EXISTS (SELECT 1 FROM twiggy_app_v1.order_events p
                          WHERE p.order_id=e.order_id AND p.sequence<e.sequence AND p.state<>'DONE')
          ORDER BY e.created_at,e.event_id FOR UPDATE OF e SKIP LOCKED LIMIT 1''',(now,))
        if not rows:return None
        event,old_fence,old_attempts,event_epoch=rows[0]
        if int(event_epoch)!=epoch: raise Conflict('Order requires recovery reconciliation.')
        fence=int(old_fence)+1;attempts=int(old_attempts)+1
        if attempts>MAX_ATTEMPTS:
            db.params("UPDATE twiggy_app_v1.order_event_delivery_v1 SET state='DEAD',worker_digest=NULL,lease_until=NULL WHERE event_id=$1",(event,))
            return {'status':'DEAD','event_id':event}
        until=now+lease_seconds
        db.params('''INSERT INTO twiggy_app_v1.order_event_delivery_v1
            (event_id,state,worker_digest,fence,lease_until,recovery_epoch,attempts,next_attempt)
            VALUES($1,'CLAIMED',$2,$3,$4,$5,$6,0)
            ON CONFLICT(event_id) DO UPDATE SET state='CLAIMED',worker_digest=EXCLUDED.worker_digest,
              fence=EXCLUDED.fence,lease_until=EXCLUDED.lease_until,recovery_epoch=EXCLUDED.recovery_epoch,
              attempts=EXCLUDED.attempts''',(event,digest,fence,until,epoch,attempts))
        return {'status':'CLAIMED','event_id':event,'fence':fence,'attempt':attempts,'lease_until':until}


def _authorized(db,epoch,event,digest,fence):
    now=_clock(db)
    rows=db.params('''SELECT e.order_id,e.sequence,e.kind,o.recovery_epoch,o.cancelled_at,d.attempts,d.lease_until
       FROM twiggy_app_v1.order_events e JOIN twiggy_app_v1.orders o ON o.id=e.order_id
       JOIN twiggy_app_v1.order_event_delivery_v1 d ON d.event_id=e.event_id
       WHERE e.event_id=$1 AND e.state='PENDING' AND d.state='CLAIMED'
         AND d.worker_digest=$2 AND d.fence=$3 AND d.lease_until>$4 AND d.recovery_epoch=$5
         AND NOT EXISTS (SELECT 1 FROM twiggy_app_v1.order_events p
                         WHERE p.order_id=e.order_id AND p.sequence<e.sequence AND p.state<>'DONE')
       FOR UPDATE OF e,d''',(event,digest,fence,now,epoch))
    if not rows:raise Conflict('Claim expired or ownership changed.')
    order,seq,kind,order_epoch,cancelled,attempts,lease_until=rows[0];seq=int(seq)
    # A competing transaction can hold the row lock beyond the initial clock
    # reading. Authority must still be live after the locks are acquired.
    now=_clock(db)
    if float(lease_until)<=now:raise Conflict('Claim expired or ownership changed.')
    if int(order_epoch)!=epoch or (seq,kind) not in ((1,'PLACED'),(2,'CANCELLED')) or (seq==2 and cancelled is None):
        raise Conflict('Order event requires reconciliation.')
    return order,seq,kind,int(attempts),now


def deliver_local(event,worker,fence):
    """Project the claimed event once; repeated delivery is idempotent."""
    _event(event);_fence(fence);digest=_worker(worker);dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);order,seq,kind,_,now=_authorized(db,epoch,event,digest,fence)
        old=db.params('SELECT order_id,sequence,kind,recovery_epoch FROM twiggy_app_v1.order_event_projection_v1 WHERE event_id=$1',(event,))
        if old and (old[0][0],int(old[0][1]),old[0][2],int(old[0][3]))!=(order,seq,kind,epoch):
            raise Conflict('Conflicting event evidence.')
        if not old:
            db.params('''INSERT INTO twiggy_app_v1.order_event_projection_v1
              (event_id,order_id,sequence,kind,recovery_epoch,projected_at) VALUES($1,$2,$3,$4,$5,$6)''',(event,order,seq,kind,epoch,now))
        return {'event_id':event,'sequence':seq,'replayed':bool(old)}


def acknowledge(event,worker,fence):
    """Acknowledge only matching local projection evidence, under the lease."""
    _event(event);_fence(fence);digest=_worker(worker);dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);order,seq,kind,_,now=_authorized(db,epoch,event,digest,fence)
        evidence=db.params('''SELECT 1 FROM twiggy_app_v1.order_event_projection_v1
          WHERE event_id=$1 AND order_id=$2 AND sequence=$3 AND kind=$4 AND recovery_epoch=$5''',(event,order,seq,kind,epoch))
        if not evidence:raise Conflict('Local projection evidence missing.')
        db.params("UPDATE twiggy_app_v1.order_event_delivery_v1 SET state='DONE',worker_digest=NULL,lease_until=NULL,acknowledged_at=$2 WHERE event_id=$1",(event,now))
        db.params("UPDATE twiggy_app_v1.order_events SET state='DONE' WHERE event_id=$1",(event,))
        return {'event_id':event,'status':'DONE'}


def defer(event,worker,fence):
    """Persist bounded backoff without storing exception text."""
    _event(event);_fence(fence);digest=_worker(worker);dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);_,_,_,attempts,now=_authorized(db,epoch,event,digest,fence)
        dead=attempts>=MAX_ATTEMPTS
        db.params('''UPDATE twiggy_app_v1.order_event_delivery_v1 SET state=$2,worker_digest=NULL,
            lease_until=NULL,next_attempt=$3 WHERE event_id=$1''',(event,'DEAD' if dead else 'RETRY',now+min(300,2**min(attempts,8))))
        return {'event_id':event,'status':'DEAD' if dead else 'RETRY'}


def customer_status(uid,digest,order_id):
    """Return bounded local-delivery status only to the authenticated owner.

    This describes the local projection, not merchant or external delivery.
    Missing, inconsistent or cross-epoch evidence is explicitly unknown.
    """
    if type(uid) is not int or uid<1 or not isinstance(digest,str) or len(digest)!=64:
        raise ValueError('Invalid customer authority.')
    if not isinstance(order_id,str) or not 1<=len(order_id)<=120 or '\x00' in order_id:
        raise ValueError('Invalid order identity.')
    dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);storage._auth(db,uid,digest)
        order=db.params('SELECT cancelled_at,recovery_epoch FROM twiggy_app_v1.orders WHERE id=$1 AND user_id=$2 FOR SHARE',(order_id,uid))
        if not order or int(order[0][1])!=epoch:return {'status':'unknown'}
        expected=2 if order[0][0] is not None else 1
        rows=db.params('''SELECT e.sequence,e.kind,e.state,d.state,p.order_id,p.sequence,p.kind,p.recovery_epoch
          FROM twiggy_app_v1.order_events e LEFT JOIN twiggy_app_v1.order_event_delivery_v1 d ON d.event_id=e.event_id
          LEFT JOIN twiggy_app_v1.order_event_projection_v1 p ON p.event_id=e.event_id
          WHERE e.order_id=$1 ORDER BY e.sequence''',(order_id,))
        if len(rows)!=expected:return {'status':'unknown'}
        for index,row in enumerate(rows,1):
            if (int(row[0]),row[1])!=(index,'PLACED' if index==1 else 'CANCELLED'):
                return {'status':'unknown'}
        if any(row[3]=='DEAD' for row in rows):return {'status':'intervention_required'}
        if any(row[2]!='DONE' or row[3]!='DONE' for row in rows):return {'status':'pending'}
        for index,row in enumerate(rows,1):
            if row[4] is None or (row[4],int(row[5]),row[6],int(row[7]))!=(order_id,index,row[1],epoch):
                return {'status':'unknown'}
        return {'status':'recorded'}


def run_once(worker):
    lease=claim(worker)
    if not lease:return {'status':'IDLE'}
    if lease['status']=='DEAD':return lease
    event=lease['event_id'];fence=lease['fence']
    try:
        deliver_local(event,worker,fence)
        return acknowledge(event,worker,fence)
    except Conflict:
        return {'event_id':event,'status':'UNKNOWN'}
    except Exception:
        try:return defer(event,worker,fence)
        except Exception:return {'event_id':event,'status':'UNKNOWN'}


def main():
    parser=argparse.ArgumentParser(description='Project PostgreSQL simulated order events locally')
    parser.add_argument('--watch',action='store_true');parser.add_argument('--interval',type=float,default=2)
    args=parser.parse_args()
    if not math.isfinite(args.interval) or not 1<=args.interval<=60:parser.error('Interval must be 1–60 seconds.')
    worker=secrets.token_urlsafe(24)
    try:
        while True:
            result=run_once(worker);print(json.dumps(result),flush=True)
            if not args.watch:break
            time.sleep(args.interval)
    except KeyboardInterrupt:pass

if __name__=='__main__':main()
