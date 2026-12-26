"""Account-scoped proposal outcome journal. Recovery never replays a write."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import time
from backend.dev_api import connect


class Pending(Exception):
    pass


def token_hash(token):
    return sha256(token.encode()).hexdigest()


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS contract_attempts (
        user_id INTEGER PRIMARY KEY REFERENCES users(id), proposal_hash TEXT NOT NULL,
        expires_at REAL NOT NULL, outcome TEXT CHECK(outcome IN ('APPLIED','REJECTED'))
    )""")


def classify(row, now=None):
    if not row:
        return 'NONE'
    if row[2] is not None:
        return row[2]
    return 'NOT_APPLIED' if (time.time() if now is None else now) >= row[1] else 'UNKNOWN'


def status_in_transaction(db, uid):
    row = db.execute('SELECT proposal_hash,expires_at,outcome FROM contract_attempts WHERE user_id=?', (uid,)).fetchone()
    return classify(row), row


def assert_clear(db, uid, allowed_hash=None, allowed_cart_operation=None):
    """Caller holds BEGIN IMMEDIATE: expired proposals cannot start or still commit."""
    from backend import cart_lifecycle
    if cart_lifecycle.pending(db,uid,allowed_cart_operation):
        raise Pending('A previous cart operation requires recovery.')
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_edit_dispatch_v1'").fetchone():
        from backend import cart_edit_journal
        if cart_edit_journal.pending(db,uid,allowed_cart_operation):
            raise Pending('A previous cart operation requires recovery.')
    status, row = status_in_transaction(db, uid)
    if row and allowed_hash is not None and row[0] == allowed_hash and status == 'REJECTED':
        raise Pending('This reviewed change was rejected and cannot be replayed.')
    if status == 'UNKNOWN' and (allowed_hash is None or row[0] != allowed_hash):
        raise Pending('A previous order-contract change is unresolved. Check its outcome first.')


def status(path, uid):
    if not Path(path).is_file():
        return 'UNAVAILABLE'
    try:
        with closing(connect(path)) as db, db:
            # The lock waits for any in-flight SQLite writer. No rows are changed.
            db.execute('BEGIN IMMEDIATE')
            return status_in_transaction(db, uid)[0]
    except Exception:
        return 'UNAVAILABLE'


def reserve(path, uid, proposal, bearer, *, workflow_authority=None, workflow_session=None):
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        setup(db)
        assert_clear(db, uid)
        if not db.execute('SELECT 1 FROM tokens WHERE token_hash=? AND user_id=?', (token_hash(bearer), uid)).fetchone():
            raise ValueError('Session no longer valid')
        digest = token_hash(proposal)
        row = db.execute('SELECT expires_at,consumed FROM cart_proposals WHERE token_hash=? AND user_id=?', (digest, uid)).fetchone()
        if not row or row[1] or row[0] <= time.time():
            raise ValueError('Proposal is no longer current')
        if workflow_authority is not None:
            from backend import approval_workflow_fences
            approval_workflow_fences.bind(db,uid,'proposal',digest,token_hash(bearer),workflow_authority,workflow_session)
        db.execute('INSERT INTO contract_attempts VALUES(?,?,?,NULL) ON CONFLICT(user_id) DO UPDATE SET proposal_hash=excluded.proposal_hash,expires_at=excluded.expires_at,outcome=NULL', (uid, digest, row[0]))


def applied(db, uid, digest):
    setup(db)
    db.execute("UPDATE contract_attempts SET outcome='APPLIED' WHERE user_id=? AND proposal_hash=? AND outcome IS NULL", (uid, digest))


def rejected(path, uid, proposal):
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        setup(db)
        digest = token_hash(proposal)
        db.execute("UPDATE contract_attempts SET outcome='REJECTED' WHERE user_id=? AND proposal_hash=? AND outcome IS NULL", (uid, digest))
        row = db.execute('SELECT outcome FROM contract_attempts WHERE user_id=? AND proposal_hash=?', (uid, digest)).fetchone()
        if row and row[0] == 'REJECTED':
            db.execute('UPDATE cart_proposals SET consumed=1 WHERE user_id=? AND token_hash=? AND consumed=0', (uid, digest))
        return row[0] if row else None
