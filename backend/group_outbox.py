"""Fenced, retryable delivery to the local group-order event consumer.

The consumer is *only* a local SQLite event projection. Claim, projection and
acknowledgement are durable transactions, but intentionally separate: a lost
ack is recovered by the projection's unique event identity. No guarantee is
made for external delivery, cancellation events or loss of this database.
Callers must run workers only as trusted operators, not from model arguments.
"""
from contextlib import closing
import argparse
import json
import secrets
import time
from backend.dev_api import connect

MAX_ATTEMPTS = 8
MAX_LEASE = 300


class Conflict(Exception):
    pass


def _binding(db):
    return json.dumps(getattr(db,'recovery_binding',None),sort_keys=True,separators=(',',':'))


def _worker(worker):
    if not isinstance(worker,str) or not 1 <= len(worker) <= 128:
        raise ValueError('Invalid worker identity.')


def claim(path,worker,*,now=None,lease_seconds=30):
    """Atomically claim one due event; expired claims are taken over fenced."""
    _worker(worker)
    if not isinstance(lease_seconds,(int,float)) or not 1 <= lease_seconds <= MAX_LEASE:
        raise ValueError('Invalid lease duration.')
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('''SELECT o.event_id,d.state,d.fence,d.attempts
            FROM group_order_outbox_v1 o LEFT JOIN group_outbox_delivery_v1 d ON d.event_id=o.event_id
            WHERE o.state='PENDING' AND (d.event_id IS NULL OR
              (d.state='RETRY' AND d.next_attempt<=?) OR (d.state='CLAIMED' AND d.lease_until<=?))
            ORDER BY o.created_at,o.event_id LIMIT 1''',(now,now)).fetchone()
        if not row:return None
        event,state,fence,attempts=row
        if state is not None and attempts>=MAX_ATTEMPTS:
            db.execute("UPDATE group_outbox_delivery_v1 SET state='DEAD',owner=NULL,lease_until=NULL,last_error='LEASE_OR_DELIVERY_LIMIT' WHERE event_id=?",(event,))
            return None
        if state is None:
            fence=1;attempts=1
            db.execute("INSERT INTO group_outbox_delivery_v1 VALUES(?,1,'CLAIMED',?,?,?,?,1,?,NULL,NULL)",
                       (event,worker,fence,now+lease_seconds,_binding(db),now))
        else:
            fence+=1;attempts+=1
            db.execute("UPDATE group_outbox_delivery_v1 SET state='CLAIMED',owner=?,fence=?,lease_until=?,recovery_binding=?,attempts=?,last_error=NULL WHERE event_id=?",
                       (worker,fence,now+lease_seconds,_binding(db),attempts,event))
        return {'event_id':event,'worker':worker,'fence':fence,'attempt':attempts,'lease_until':now+lease_seconds}


def _authorized(db,event,worker,fence,now):
    row=db.execute('''SELECT o.order_id,d.attempts FROM group_outbox_delivery_v1 d
        JOIN group_order_outbox_v1 o ON o.event_id=d.event_id
        WHERE d.event_id=? AND d.state='CLAIMED' AND d.owner=? AND d.fence=?
        AND d.lease_until>? AND d.recovery_binding=? AND o.state='PENDING' ''',(event,worker,fence,now,_binding(db))).fetchone()
    if not row:raise Conflict('Claim expired or ownership changed.')
    return row


def deliver_local(path,event,worker,fence,*,now=None):
    """Persist one local consumer effect while validating the lease in-lock."""
    _worker(worker);now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');order,_=_authorized(db,event,worker,fence,now)
        previous=db.execute('SELECT order_id,kind,schema_version FROM group_order_events_v1 WHERE event_id=?',(event,)).fetchone()
        if previous and tuple(previous)!=(order,'ORDER_PLACED',1):raise Conflict('Conflicting consumer evidence.')
        if not previous:
            db.execute("INSERT INTO group_order_events_v1 VALUES(?,?,'ORDER_PLACED',1,?)",(event,order,now))
        return {'event_id':event,'order_id':order,'replayed':bool(previous)}


def acknowledge(path,event,worker,fence,*,now=None):
    """Acknowledge only verified local consumer evidence, within the lease."""
    _worker(worker);now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');order,_=_authorized(db,event,worker,fence,now)
        if not db.execute("SELECT 1 FROM group_order_events_v1 WHERE event_id=? AND order_id=? AND kind='ORDER_PLACED' AND schema_version=1",(event,order)).fetchone():
            raise Conflict('Consumer evidence missing.')
        db.execute("UPDATE group_outbox_delivery_v1 SET state='DONE',owner=NULL,lease_until=NULL,acknowledged_at=? WHERE event_id=?",(now,event))
        db.execute("UPDATE group_order_outbox_v1 SET state='DONE' WHERE event_id=? AND state='PENDING'",(event,))
        return {'event_id':event,'status':'DONE'}


def customer_status(path,uid,group_id,order_id,*,bearer_digest=None):
    """Expose only bounded local projection status to a current order member."""
    with closing(connect(path,mode='ro')) as db:
        from backend import collaborative_groups as groups
        db.execute('BEGIN');groups._authority(db,uid,bearer_digest)
        row=db.execute('''SELECT o.event_id,d.state,e.order_id,e.kind,e.schema_version,o.state
            FROM group_order_members_v1 gm
            JOIN collaborative_members_v1 m ON m.group_id=gm.group_id AND m.user_id=gm.user_id
            JOIN group_order_outbox_v1 o ON o.order_id=gm.order_id
            LEFT JOIN group_outbox_delivery_v1 d ON d.event_id=o.event_id
            LEFT JOIN group_order_events_v1 e ON e.event_id=o.event_id
            WHERE gm.user_id=? AND gm.group_id=? AND gm.order_id=?''',(uid,group_id,order_id)).fetchone()
        if not row:return {'status':'unknown'}
        if row[1]=='DEAD':return {'status':'intervention_required'}
        if row[2] is not None:
            return {'status':'recorded' if (row[2],row[3],row[4])==(order_id,'ORDER_PLACED',1) else 'unknown'}
        if row[5]=='DONE' or row[1]=='DONE':return {'status':'unknown'}
        return {'status':'pending'}


def defer(path,event,worker,fence,*,now=None):
    """Record a bounded retry without saving exception text or personal data."""
    _worker(worker);now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE');_,attempts=_authorized(db,event,worker,fence,now)
        dead=attempts>=MAX_ATTEMPTS
        delay=min(300,2**min(attempts,8))
        db.execute("UPDATE group_outbox_delivery_v1 SET state=?,owner=NULL,lease_until=NULL,next_attempt=?,last_error='LOCAL_DELIVERY_FAILED' WHERE event_id=?",
                   ('DEAD' if dead else 'RETRY',now+delay,event))
        return {'event_id':event,'status':'DEAD' if dead else 'RETRY','next_attempt':now+delay}


def run_once(path,worker=None):
    worker=worker or secrets.token_urlsafe(18);lease=claim(path,worker)
    if lease is None:return {'status':'IDLE'}
    try:
        deliver_local(path,lease['event_id'],worker,lease['fence'])
        return acknowledge(path,lease['event_id'],worker,lease['fence'])
    except Conflict:
        # Ownership is no longer ours; do not override a new worker's state.
        return {'event_id':lease['event_id'],'status':'UNKNOWN'}
    except Exception:
        try:return defer(path,lease['event_id'],worker,lease['fence'])
        except Exception:return {'event_id':lease['event_id'],'status':'UNKNOWN'}


def main():
    parser=argparse.ArgumentParser(description='Deliver local simulated group-order events')
    parser.add_argument('--database',required=True)
    parser.add_argument('--watch',action='store_true',help='Continue polling until interrupted')
    parser.add_argument('--interval',type=float,default=2.0,help='Polling interval in seconds (1 to 60)')
    args=parser.parse_args()
    if not 1 <= args.interval <= 60:parser.error('interval must be between 1 and 60 seconds')
    worker=secrets.token_urlsafe(18)
    try:
        while True:
            status=run_once(args.database,worker)['status']
            if status!='IDLE' or not args.watch:print(status,flush=True)
            if not args.watch:break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass


if __name__=='__main__':main()
