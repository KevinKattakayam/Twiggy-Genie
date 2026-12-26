"""Owner-bound request drafts; cart and account policies remain authoritative.

Draft edits are not approvals and cannot mutate a cart. References expire and
must be independently reverified after every revision.
"""
from contextlib import closing
import json
import secrets
import time

from backend import commerce, request_intelligence
from backend.dev_api import connect

TTL_SECONDS = 1800
MAX_ACTIVE_PER_OWNER = 64


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS commerce_requests (
        request_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
        revision INTEGER NOT NULL CHECK (revision >= 1), state TEXT NOT NULL,
        expires_at REAL NOT NULL, status TEXT NOT NULL CHECK (status IN ('active','closed')))""")
    db.execute('CREATE INDEX IF NOT EXISTS commerce_requests_owner ON commerce_requests(user_id, status)')


def _validated(state):
    state = request_intelligence.RequestState.model_validate(state)
    # Draft clients cannot claim account/order review or manufacture authority.
    if any(item.scope != 'request' or item.source != 'conversation' or item.review != 'unreviewed'
           for item in state.requirements):
        raise commerce.Rejected('Only unreviewed conversational requirements belong in a request draft.')
    return state


def create(db_path, uid, state, *, now=None, expected_fingerprint=None):
    stamp = time.time() if now is None else now
    state = _validated(state)
    if state.revision != 1:
        raise commerce.Rejected('New requests must start at revision one.')
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM users WHERE id=?', (uid,)).fetchone():
            raise commerce.Rejected('Profile not found.')
        if expected_fingerprint is not None:
            from backend import proposals
            user, conf, _, _, fingerprint = proposals.current(db,uid)
            if fingerprint != expected_fingerprint:
                raise commerce.Rejected('Account or cart changed; review again.')
            if request_intelligence.compose(user,conf,state)['status']=='REJECTED':
                raise commerce.Rejected('Request conflicts with current restrictions.')
        setup(db)
        db.execute("DELETE FROM commerce_requests WHERE user_id=? AND (expires_at<=? OR status='closed')", (uid, stamp))
        active = db.execute("SELECT count(*) FROM commerce_requests WHERE user_id=? AND status='active'", (uid,)).fetchone()[0]
        if active >= MAX_ACTIVE_PER_OWNER:
            raise commerce.Rejected('Too many active requests. Close one or wait for expiry.')
        request_id = secrets.token_urlsafe(24)
        db.execute('INSERT INTO commerce_requests VALUES(?,?,?,?,?,?)',
                   (request_id, uid, 1, state.model_dump_json(), stamp + TTL_SECONDS, 'active'))
        from backend import request_checkpoint
        request_checkpoint.record(db,uid,request_id,1,state.model_dump(),stamp+TTL_SECONDS,stamp)
    return {'request_id':request_id, 'revision':1, 'expires_at':stamp + TTL_SECONDS}


def _load(db, uid, request_id, stamp):
    setup(db)
    row = db.execute('SELECT revision,state,expires_at,status FROM commerce_requests WHERE request_id=? AND user_id=?',
                     (request_id, uid)).fetchone()
    if row is None:
        raise commerce.Rejected('Request unavailable.')
    revision, raw, expiry, status = row
    if status != 'active' or stamp >= expiry:
        raise commerce.Rejected('Request expired or closed.')
    state = _validated(json.loads(raw))
    if state.revision != revision:
        raise commerce.Rejected('Request state is inconsistent.')
    return {'request_id':request_id, 'revision':revision, 'expires_at':expiry,
            'state':state.model_dump()}


def read(db_path, uid, request_id, *, now=None):
    with closing(connect(db_path)) as db:
        return _load(db, uid, request_id, time.time() if now is None else now)


def revise(db_path, uid, request_id, expected_revision, state, *, now=None):
    stamp = time.time() if now is None else now
    state = _validated(state)
    if type(expected_revision) is not int or state.revision != expected_revision + 1:
        raise commerce.Rejected('Invalid request revision.')
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        current = _load(db, uid, request_id, stamp)
        if current['revision'] != expected_revision:
            raise commerce.Rejected('Request changed; review it again.')
        db.execute('UPDATE commerce_requests SET revision=?,state=? WHERE request_id=? AND user_id=?',
                   (state.revision, state.model_dump_json(), request_id, uid))
        from backend import request_checkpoint
        request_checkpoint.record(db,uid,request_id,state.revision,state.model_dump(),current['expires_at'],stamp,previous_revision=expected_revision)
    return {'request_id':request_id, 'revision':state.revision, 'expires_at':current['expires_at'],
            'state':state.model_dump()}


def close(db_path, uid, request_id, expected_revision, *, now=None):
    stamp = time.time() if now is None else now
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        current = _load(db, uid, request_id, stamp)
        if type(expected_revision) is not int or current['revision'] != expected_revision:
            raise commerce.Rejected('Request changed; review it again.')
        db.execute("UPDATE commerce_requests SET status='closed' WHERE request_id=? AND user_id=?", (request_id,uid))
        from backend import request_checkpoint
        if request_checkpoint.available(db):db.execute('DELETE FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=?',(request_id,uid))
    return {'request_id':request_id, 'status':'closed'}


def edit_draft(db_path, uid, request_id, batch, *, now=None, expected_fingerprint=None, reviewed_multilingual=None):
    """Atomically revise a temporary request without mutating cart or policies."""
    stamp=time.time() if now is None else now
    batch=request_intelligence.DraftRequirementBatch.model_validate(batch)
    with closing(connect(db_path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if expected_fingerprint is not None:
            from backend import proposals
            # Reading settings may lazily create an empty settings row.  Keep
            # review-only edits free of incidental commerce writes.
            db.execute('SAVEPOINT fingerprint_policy_read')
            try:
                current_fingerprint=proposals.current(db, uid)[-1]
            finally:
                db.execute('ROLLBACK TO fingerprint_policy_read')
                db.execute('RELEASE fingerprint_policy_read')
            if current_fingerprint != expected_fingerprint:
                raise commerce.Rejected('Account or cart changed; review again.')
        current=_load(db,uid,request_id,stamp)
        state=request_intelligence.RequestState.model_validate(current['state'])
        try:
            revised=request_intelligence.apply_draft_edits(state,batch)
            user=commerce.profile(db,uid)
            # settings() may materialize an empty cart-settings row. Keep this
            # search-draft operation free of order/cart writes, even for a new user.
            db.execute('SAVEPOINT draft_policy_read')
            try:
                conf=commerce.settings(db,uid)
            finally:
                db.execute('ROLLBACK TO draft_policy_read')
                db.execute('RELEASE draft_policy_read')
            composition=request_intelligence.compose(user,conf,revised)
            if composition['status']=='REJECTED':
                raise ValueError('The requirements conflict with existing restrictions')
        except ValueError as error:
            raise commerce.Rejected(str(error)) from None
        db.execute('UPDATE commerce_requests SET revision=?,state=? WHERE request_id=? AND user_id=?',
                   (revised.revision,revised.model_dump_json(),request_id,uid))
        from backend import request_checkpoint
        request_checkpoint.record(db,uid,request_id,revised.revision,revised.model_dump(),current['expires_at'],stamp,previous_revision=batch.expected_revision)
        review_revision=None
        if reviewed_multilingual is not None:
            from backend import multilingual_checkpoint_v13
            if not isinstance(reviewed_multilingual,tuple) or len(reviewed_multilingual)!=2:
                raise commerce.Rejected('Reviewed interpretation unavailable.')
            review_revision=multilingual_checkpoint_v13.record(db,uid,request_id,*reviewed_multilingual,stamp,current['expires_at'])
    return {'request_id':request_id,'revision':revised.revision,'expires_at':current['expires_at'],
            'state':revised.model_dump(),'composition':composition,**({'saved_multilingual_review_revision':review_revision} if review_revision else {})}
