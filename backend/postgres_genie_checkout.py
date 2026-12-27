"""Durable owner-scoped checkout recovery for PostgreSQL Genie.

The marker contains hashes rather than customer tokens. Recovery obtains the
same cart and confirmation row locks as placement and invalidates an unconsumed
confirmation before declaring noncommit. It never replays placement.
"""
from hashlib import sha256
import re
from backend import postgres_app_storage as storage
from backend.postgres_workflow_pilot import connection, transaction


def _hash(value):
    if not isinstance(value,str) or not 1<=len(value)<=200:raise storage.Rejected('Invalid checkout identity.')
    return sha256(value.encode()).hexdigest()


def require_clear(db,uid,epoch):
    """Call while holding the customer's cart write lock."""
    row=db.params('SELECT state,recovery_epoch FROM twiggy_app_v1.genie_checkout_v1 WHERE user_id=$1',(uid,))
    if row and (int(row[0][1])!=epoch or row[0][0]=='DISPATCHED'):
        raise storage.Rejected('An earlier order requires reconciliation.')


def pending(uid,digest):
    dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);storage._auth(db,uid,digest)
        row=db.params('SELECT state,recovery_epoch FROM twiggy_app_v1.genie_checkout_v1 WHERE user_id=$1',(uid,))
        return bool(row and (int(row[0][1])!=epoch or row[0][0]=='DISPATCHED'))


def prepare(uid,digest,confirmation,review,session):
    """Persist intent before dispatch; a live confirmation alone is not approval."""
    confirmation_hash=_hash(confirmation); review_hash=_hash(review); session_hash=_hash(session)
    dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);storage._auth(db,uid,digest)
        if not db.params('SELECT 1 FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,)):
            raise storage.Rejected('Cart unavailable.')
        require_clear(db,uid,epoch)
        rows=db.params('''SELECT expires_at,consumed,recovery_epoch FROM twiggy_app_v1.confirmations
                          WHERE token_hash=$1 AND user_id=$2 FOR UPDATE''',(confirmation_hash,uid))
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        if not rows or rows[0][1]!='f' or int(rows[0][2])!=epoch or float(rows[0][0])<=now:
            raise storage.Rejected('Preview is unavailable or expired.')
        db.params('''INSERT INTO twiggy_app_v1.genie_checkout_v1
          (user_id,confirmation_hash,review_hash,session_hash,recovery_epoch,state,created_at,resolved_at)
          VALUES($1,$2,$3,$4,$5,'DISPATCHED',$6,NULL)
          ON CONFLICT(user_id) DO UPDATE SET confirmation_hash=EXCLUDED.confirmation_hash,
          review_hash=EXCLUDED.review_hash,session_hash=EXCLUDED.session_hash,recovery_epoch=EXCLUDED.recovery_epoch,
          state='DISPATCHED',created_at=EXCLUDED.created_at,resolved_at=NULL''',
          (uid,confirmation_hash,review_hash,session_hash,epoch,now))


def reconcile(uid,digest,*,review=None,stage_session=None):
    """Fence a missing placement or recover a committed order without replay."""
    dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        storage._guard(db,epoch);storage._auth(db,uid,digest)
        if not db.params('SELECT 1 FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,)):
            raise storage.Rejected('Cart unavailable.')
        rows=db.params('''SELECT confirmation_hash,review_hash,session_hash,recovery_epoch,state
                          FROM twiggy_app_v1.genie_checkout_v1 WHERE user_id=$1 FOR UPDATE''',(uid,))
        if not rows:return {'status':'UNAVAILABLE'}
        confirmation,review_hash,session_hash,stored_epoch,state=rows[0]
        if int(stored_epoch)!=epoch:return {'status':'UNKNOWN'}
        if review is not None and (_hash(review)!=review_hash or stage_session is None or _hash(stage_session)!=session_hash):
            return {'status':'UNAVAILABLE'}
        confirms=db.params('''SELECT consumed FROM twiggy_app_v1.confirmations
                              WHERE token_hash=$1 AND user_id=$2 AND recovery_epoch=$3 FOR UPDATE''',(confirmation,uid,epoch))
        if not confirms:return {'status':'UNKNOWN'}
        orders=db.params('''SELECT id,snapshot::text,placed_at,cancelled_at FROM twiggy_app_v1.orders
                           WHERE user_id=$1 AND confirmation_hash=$2 AND recovery_epoch=$3''',(uid,confirmation,epoch))
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        if orders:
            if confirms[0][0]!='t' or state=='FENCED':return {'status':'UNKNOWN'}
            db.params("UPDATE twiggy_app_v1.genie_checkout_v1 SET state='COMMITTED',resolved_at=$2 WHERE user_id=$1",(uid,now))
            row=orders[0]
            return {'status':'OK','order_id':row[0]}
        if confirms[0][0]!='f' or state=='COMMITTED':return {'status':'UNKNOWN'}
        if state=='DISPATCHED':
            # This lock serializes against place(); a previously admitted call
            # can no longer consume the expired confirmation after this commits.
            db.params('UPDATE twiggy_app_v1.confirmations SET expires_at=0 WHERE token_hash=$1 AND user_id=$2',(confirmation,uid))
            db.params("UPDATE twiggy_app_v1.genie_checkout_v1 SET state='FENCED',resolved_at=$2 WHERE user_id=$1",(uid,now))
        return {'status':'NOT_COMMITTED'}
