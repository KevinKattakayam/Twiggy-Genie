"""Read-only, short-lived recovery capability for the local development UI.

The cookie secret and MCP bearer are never stored. This is not a login system.
"""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
import time
from backend.dev_api import connect
from backend.commerce import order_status

TTL_SECONDS = 24 * 60 * 60

class PlacementPending(ValueError):
    def __init__(self, expiry):
        super().__init__('An earlier placement remains unresolved')
        self.expires_at = datetime.fromtimestamp(expiry, timezone.utc).isoformat()


def digest(value):
    return sha256(value.encode('utf-8')).hexdigest()

def setup(db_path):
    with closing(connect(db_path)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS genie_recovery (
            session_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            confirmation_hash TEXT NOT NULL, expires_at REAL NOT NULL
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS genie_approval_retries (
            session_hash TEXT PRIMARY KEY REFERENCES genie_recovery(session_hash) ON DELETE CASCADE,
            review_hash TEXT NOT NULL, stage TEXT NOT NULL CHECK(stage IN ('order','high_value'))
        )''')

def save(db_path, session_secret, user_id, confirmation_id, bearer_token, *, review_id=None, review_stage=None, workflow_authority=None):
    if ((review_id is None) != (review_stage is None)
            or (review_id is not None and (not isinstance(review_id,str) or not review_id or len(review_id)>100
                                           or review_stage not in ('order','high_value')))):
        raise ValueError('Invalid approved review identity')
    if not Path(db_path).is_file():
        raise FileNotFoundError('Recovery database is unavailable')
    with closing(connect(db_path, mode='rw')) as db, db:
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('BEGIN IMMEDIATE')
        user = db.execute('SELECT user_id FROM tokens WHERE token_hash=?', (digest(bearer_token),)).fetchone()
        confirmation = db.execute('SELECT user_id FROM confirmations WHERE token_hash=?', (digest(confirmation_id),)).fetchone()
        if not user or not confirmation or user[0] != user_id or confirmation[0] != user_id:
            raise ValueError('Recovery database does not match the authenticated MCP user and preview')
        unresolved = db.execute(
            'SELECT expires_at FROM genie_recovery r WHERE r.user_id=? AND r.expires_at>? '
            'AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.user_id=r.user_id AND o.confirmation_hash=r.confirmation_hash)',
            (user_id, time.time())).fetchone()
        if unresolved:
            raise PlacementPending(unresolved[0])
        if workflow_authority is not None:
            from backend import approval_workflow_fences
            approval_workflow_fences.bind(db,user_id,'checkout',digest(confirmation_id),digest(bearer_token),workflow_authority,session_secret)
        db.execute('''INSERT INTO genie_recovery(session_hash,user_id,confirmation_hash,expires_at)
                      VALUES(?,?,?,?) ON CONFLICT(session_hash) DO UPDATE SET
                      user_id=excluded.user_id,confirmation_hash=excluded.confirmation_hash,expires_at=excluded.expires_at''',
                   (digest(session_secret), user_id, digest(confirmation_id), time.time()+TTL_SECONDS))
        # Replacing a session's confirmation must never attach the prior
        # review identity to the new operation.
        db.execute('DELETE FROM genie_approval_retries WHERE session_hash=?',(digest(session_secret),))
        if review_id is not None:
            db.execute('INSERT INTO genie_approval_retries(session_hash,review_hash,stage) VALUES(?,?,?)',
                       (digest(session_secret),digest(review_id),review_stage))

def forget(db_path, session_secret):
    with closing(connect(db_path)) as db, db:
        db.execute('DELETE FROM genie_approval_retries WHERE session_hash=?',(digest(session_secret),))
        db.execute('DELETE FROM genie_recovery WHERE session_hash=?', (digest(session_secret),))


def lookup_approval(db_path, session_secret, review_id, stage):
    """Return only an already committed order; never dispatch a placement."""
    if (not session_secret or not isinstance(review_id,str) or not review_id
            or len(review_id)>100 or stage not in ('order','high_value') or not Path(db_path).is_file()):
        return {'status':'UNAVAILABLE'}
    try:
        with closing(connect(db_path,mode='ro')) as db:
            db.execute('BEGIN')
            row=db.execute('''SELECT r.user_id,r.confirmation_hash,r.expires_at
                FROM genie_recovery r JOIN genie_approval_retries a ON a.session_hash=r.session_hash
                WHERE r.session_hash=? AND a.review_hash=? AND a.stage=? AND r.expires_at>?''',
                (digest(session_secret),digest(review_id),stage,time.time())).fetchone()
            if not row:return {'status':'UNAVAILABLE'}
            order=db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE user_id=? AND confirmation_hash=?',row[:2]).fetchone()
            if not order:return {'status':'UNKNOWN'}
            return {'status':'OK','order':order_status(order,time.time())}
    except (OSError,sqlite3.Error):
        return {'status':'UNAVAILABLE'}

def lookup(db_path, session_secret):
    """Return order, unresolved, or unavailable; absence is never proof of failure."""
    if not session_secret or not Path(db_path).is_file():
        return {'status':'UNAVAILABLE'}
    try:
        with closing(connect(db_path, mode='ro')) as db:
            rec = db.execute('SELECT user_id,confirmation_hash,expires_at FROM genie_recovery WHERE session_hash=? AND expires_at>?', (digest(session_secret),time.time())).fetchone()
            if not rec:
                return {'status':'UNAVAILABLE'}
            row = db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE user_id=? AND confirmation_hash=?', rec[:2]).fetchone()
            if not row:
                return {'status':'UNKNOWN','expires_at':datetime.fromtimestamp(rec[2], timezone.utc).isoformat()}
            return {'status':'OK','order':order_status(row,time.time())}
    except (OSError, sqlite3.Error):
        return {'status':'UNAVAILABLE'}
