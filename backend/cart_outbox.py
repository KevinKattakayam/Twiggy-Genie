"""Bounded internal SQLite outbox for committed identified cart additions.

This internal projection provides no external delivery or exactly-once claim.
Claims use expiring leases and processing is idempotent within the same DB.
"""
from contextlib import closing
from hashlib import sha256
import secrets
import time
from backend.dev_api import connect

MAX_ATTEMPTS=3


def setup(db):
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    db.execute('''CREATE TABLE IF NOT EXISTS cart_outbox_v1 (
        event_id TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),operation_id TEXT NOT NULL,
        cart_version INTEGER NOT NULL,created_at INTEGER NOT NULL,state TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,lease_token TEXT,lease_until REAL,last_error TEXT,
        UNIQUE(user_id,operation_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS cart_event_projection_v1 (
        event_id TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),
        operation_id TEXT NOT NULL,cart_version INTEGER NOT NULL,processed_at INTEGER NOT NULL)''')


def enqueue(db,uid,operation_id,version):
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    event_id=sha256(('cart-add-v1:'+str(uid)+':'+operation_id).encode()).hexdigest()
    db.execute("INSERT INTO cart_outbox_v1(event_id,user_id,operation_id,cart_version,created_at,state) VALUES(?,?,?,?,?,'PENDING')",
               (event_id,uid,operation_id,version,int(time.time())))
    return event_id


def claim(path,*,now=None,lease_seconds=30):
    if not 1<=lease_seconds<=300:raise ValueError('Invalid lease.')
    now=time.time() if now is None else now
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        # An expired final lease is terminal, not silently dropped.
        db.execute("UPDATE cart_outbox_v1 SET state='DEAD',last_error='LEASE_EXHAUSTED',lease_token=NULL,lease_until=NULL "
                   "WHERE state='PROCESSING' AND lease_until<=? AND attempts>=?",(now,MAX_ATTEMPTS))
        row=db.execute("SELECT event_id FROM cart_outbox_v1 WHERE attempts<? AND (state='PENDING' OR (state='PROCESSING' AND lease_until<=?)) ORDER BY created_at,event_id LIMIT 1",(MAX_ATTEMPTS,now)).fetchone()
        if not row:return None
        token=secrets.token_urlsafe(18)
        db.execute("UPDATE cart_outbox_v1 SET state='PROCESSING',attempts=attempts+1,lease_token=?,lease_until=? WHERE event_id=?",(token,now+lease_seconds,row[0]))
        return {'event_id':row[0],'lease_token':token}


def complete(path,event_id,token,*,now=None):
    now=time.time() if now is None else now
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute("SELECT user_id,operation_id,cart_version,lease_until FROM cart_outbox_v1 WHERE event_id=? AND state='PROCESSING' AND lease_token=?",(event_id,token)).fetchone()
        if not row or row[3]<=now:return False
        db.execute('INSERT OR IGNORE INTO cart_event_projection_v1 VALUES(?,?,?,?,?)',(event_id,row[0],row[1],row[2],int(now)))
        db.execute("UPDATE cart_outbox_v1 SET state='DONE',lease_token=NULL,lease_until=NULL,last_error=NULL WHERE event_id=?",(event_id,))
        return True


def fail(path,event_id,token,*,retryable,now=None):
    if type(retryable) is not bool:raise ValueError('Invalid failure classification.')
    now=time.time() if now is None else now
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE');setup(db)
        row=db.execute("SELECT attempts,lease_until FROM cart_outbox_v1 WHERE event_id=? AND state='PROCESSING' AND lease_token=?",(event_id,token)).fetchone()
        if not row or row[1]<=now:return False
        terminal=not retryable or row[0]>=MAX_ATTEMPTS
        db.execute('UPDATE cart_outbox_v1 SET state=?,last_error=?,lease_token=NULL,lease_until=NULL WHERE event_id=?',
                   ('DEAD' if terminal else 'PENDING','TERMINAL' if not retryable else 'RETRYABLE',event_id))
        return True
