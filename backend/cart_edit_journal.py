"""Identified SQLite cart quantity/removal mutations and authoritative recovery.

This is a local database transaction protocol, not an external exactly-once
promise. The host must route identified edits through this module and include
``pending`` in the account-wide mutation admission guard. Direct, independently
authorized customer/MCP edits do not need an agent lease.
"""
from contextlib import closing
from hashlib import sha256
import json
import time

from backend import cart_lifecycle, commerce, contract_recovery, workflow_lease
from backend.dev_api import connect


Conflict = cart_lifecycle.Conflict


def _binding(db):
    value = getattr(db, 'recovery_binding', None)
    return json.dumps(value, sort_keys=True, separators=(',', ':')) if value is not None else None


def _request(workflow, dish, quantity, operation, version):
    cart_lifecycle.identity(workflow)
    if (not isinstance(dish, str) or not dish or len(dish) > 120 or
            type(quantity) is not int or type(version) is not int or version < 0 or
            operation not in ('set', 'remove') or
            (operation == 'set' and not 0 <= quantity <= 20) or
            (operation == 'remove' and quantity != 1)):
        raise Conflict('Invalid cart edit.')
    data = {'protocol': 'cart-edit-v1', 'workflow': workflow, 'dish': dish,
            'quantity': quantity, 'operation': operation, 'cart_version': version}
    return sha256(json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def pending(db, uid, allowed=None):
    """Return another unresolved edit identity, while the caller holds a lock."""
    row = db.execute("SELECT operation_id FROM cart_edit_dispatch_v1 WHERE user_id=? "
                     "AND state IN ('PREPARED','DISPATCH_PENDING','COMMITTED_PENDING_ACK') "
                     "AND operation_id != COALESCE(?, '') LIMIT 1", (uid, allowed)).fetchone()
    return row[0] if row else None


def _fenced(db, uid, operation, workflow, digest, fence):
    if digest is not None:
        try:
            workflow_lease.assert_current(db, workflow, uid, digest, fence)
        except workflow_lease.LeaseConflict:
            raise Conflict('Workflow lease is stale or cancelled.') from None
    elif db.execute('SELECT 1 FROM workflow_leases_v1 WHERE workflow_id=?', (workflow,)).fetchone():
        raise Conflict('Workflow lease required.')


def prepare(path, uid, operation_id, workflow, dish, quantity, operation, version,
            *, expected_recovery_binding=None, expected_lease=None, bearer_digest=None):
    cart_lifecycle.identity(operation_id)
    request_hash = _request(workflow, dish, quantity, operation, version)
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        if expected_recovery_binding is not None and getattr(db, 'recovery_binding', None) != expected_recovery_binding:
            raise Conflict('Workflow recovery generation changed.')
        if not db.execute('SELECT 1 FROM users WHERE id=?', (uid,)).fetchone():
            raise Conflict('Account unavailable.')
        row = db.execute('SELECT request_hash,state FROM cart_edit_dispatch_v1 WHERE user_id=? AND operation_id=?',
                         (uid, operation_id)).fetchone()
        if row:
            if row[0] != request_hash:
                raise Conflict('Operation identity conflicts with an earlier request.')
            return row[1]
        if (db.execute('SELECT 1 FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?', (uid, operation_id)).fetchone()
                or db.execute('SELECT 1 FROM cart_operations_v1 WHERE user_id=? AND operation_id=?', (uid, operation_id)).fetchone()):
            raise Conflict('Operation identity conflicts with an earlier request.')
        if pending(db, uid) or cart_lifecycle.pending(db, uid):
            raise Conflict('Another cart operation requires recovery.')
        try:
            contract_recovery.assert_clear(db, uid)
        except contract_recovery.Pending as error:
            raise Conflict(str(error)) from None
        digest, fence = expected_lease if expected_lease is not None else (None, None)
        _fenced(db, uid, operation_id, workflow, digest, fence)
        if db.execute('SELECT count(*) FROM cart_edit_dispatch_v1 WHERE user_id=?', (uid,)).fetchone()[0] >= 1000:
            raise Conflict('Operation retention limit reached.')
        row = db.execute('SELECT version FROM cart_settings WHERE user_id=?', (uid,)).fetchone()
        if (row[0] if row else 0) != version:
            raise Conflict('Cart changed; review again.')
        now = int(time.time())
        db.execute('INSERT INTO cart_edit_dispatch_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (uid, operation_id, workflow, request_hash, version, 'PREPARED', _binding(db), digest, fence, None, None, now, now))
        return 'PREPARED'


def dispatch(path, uid, operation_id, *, bearer_digest=None):
    cart_lifecycle.identity(operation_id)
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        row = db.execute('SELECT workflow_id,state,recovery_binding,worker_digest,fence FROM cart_edit_dispatch_v1 '
                         'WHERE user_id=? AND operation_id=?', (uid, operation_id)).fetchone()
        if not row or row[1] not in ('PREPARED', 'DISPATCH_PENDING') or row[2] != _binding(db):
            raise Conflict('Operation cannot be dispatched.')
        _fenced(db, uid, operation_id, row[0], row[3], row[4])
        db.execute("UPDATE cart_edit_dispatch_v1 SET state='DISPATCH_PENDING',updated_at=? WHERE user_id=? AND operation_id=?",
                   (int(time.time()), uid, operation_id))


def apply(path, uid, operation_id, workflow, dish, quantity, operation, version, *, require_lease=False, bearer_digest=None):
    cart_lifecycle.identity(operation_id)
    request_hash = _request(workflow, dish, quantity, operation, version)
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        row = db.execute('SELECT request_hash,state,recovery_binding,worker_digest,fence,result_version,result_quantity '
                         'FROM cart_edit_dispatch_v1 WHERE user_id=? AND operation_id=?', (uid, operation_id)).fetchone()
        if not row or row[0] != request_hash:
            raise Conflict('Operation identity is unknown or conflicts with an earlier request.')
        if require_lease and (row[3] is None or row[4] is None):
            raise Conflict('Workflow lease is required for this dispatch.')
        if row[1] in ('COMMITTED', 'COMMITTED_PENDING_ACK'):
            user, conf, items = commerce.profile(db, uid), commerce.settings(db, uid), commerce.rows(db, uid)
            restaurants = commerce.catalog(db)
            try:
                current = commerce.snapshot(user, conf, items, restaurants, require_items=False)
            except commerce.Rejected as reason:
                current = commerce.cart_for_review(user, conf, items, restaurants, reason)
            return {**current, 'operation': {'id': operation_id, 'status': 'COMMITTED',
                    'result_cart_version': row[5], 'result_quantity': row[6], 'replayed': True}}
        if row[1] != 'DISPATCH_PENDING' or row[2] != _binding(db):
            raise Conflict('Operation is not dispatchable.')
        _fenced(db, uid, operation_id, workflow, row[3], row[4])
        if pending(db, uid, operation_id) or cart_lifecycle.pending(db, uid):
            raise Conflict('Another cart operation requires recovery.')
        try:
            contract_recovery.assert_clear(db, uid, allowed_cart_operation=operation_id)
        except contract_recovery.Pending as error:
            raise Conflict(str(error)) from None
        user, conf, items = commerce.profile(db, uid), commerce.settings(db, uid), commerce.rows(db, uid)
        if conf['version'] != version:
            raise Conflict('Cart changed; review again.')
        if dish not in items:
            raise Conflict('Dish is not in the cart.')
        from backend import cart_reconstruction_evidence
        cart_evidence_before = cart_reconstruction_evidence.capture_before(db,uid)
        old_quantity = items[dish]
        result_quantity = 0 if operation == 'remove' else quantity
        if result_quantity:
            items[dish] = result_quantity
        else:
            del items[dish]
        conf['version'] += 1
        restaurants = commerce.catalog(db)
        try:
            result = commerce.snapshot(user, conf, items, restaurants, require_items=False)
        except commerce.Rejected as reason:
            if result_quantity >= old_quantity:
                raise
            result = commerce.cart_for_review(user, conf, items, restaurants, reason)
        db.execute('DELETE FROM cart_items WHERE user_id=?', (uid,))
        db.executemany('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)',
                       [(uid, key, value) for key, value in items.items()])
        db.execute('UPDATE cart_settings SET version=? WHERE user_id=?', (conf['version'], uid))
        db.execute("UPDATE cart_edit_dispatch_v1 SET state='COMMITTED_PENDING_ACK',result_version=?,result_quantity=?,updated_at=? "
                   'WHERE user_id=? AND operation_id=?',
                   (conf['version'], result_quantity, int(time.time()), uid, operation_id))
        cart_reconstruction_evidence.capture_committed(db,uid,operation_id,workflow,dish,quantity,operation,version,request_hash,cart_evidence_before)
        return {**result, 'operation': {'id': operation_id, 'status': 'COMMITTED',
                                      'result_cart_version': conf['version'], 'result_quantity': result_quantity,
                                      'replayed': False}}


def inspect(path, uid, operation_id, *, bearer_digest=None):
    """Read owner-bound committed evidence; absence is not proof of noncommit."""
    cart_lifecycle.identity(operation_id)
    with closing(connect(path, mode='ro')) as db:
        if bearer_digest is not None:
            db.execute('BEGIN')
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        row = db.execute('SELECT state,result_version,result_quantity FROM cart_edit_dispatch_v1 WHERE user_id=? AND operation_id=?',
                         (uid, operation_id)).fetchone()
        if not row or row[0] not in ('COMMITTED_PENDING_ACK', 'COMMITTED'):
            return {'status': 'UNKNOWN'}
        return {'status': 'COMMITTED', 'operation_id': operation_id,
                'result_cart_version': row[1], 'result_quantity': row[2]}


def reconcile(path, uid, operation_id, *, bearer_digest=None):
    """Close an identity under the same SQLite write lock as its mutation."""
    cart_lifecycle.identity(operation_id)
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if bearer_digest is not None:
            from backend import transaction_authority
            if not transaction_authority.valid(db,uid,bearer_digest):raise Conflict('Authorization expired or revoked.')
        row = db.execute('SELECT state,recovery_binding,result_version,result_quantity FROM cart_edit_dispatch_v1 '
                         'WHERE user_id=? AND operation_id=?', (uid, operation_id)).fetchone()
        if not row:
            return {'status': 'UNKNOWN'}
        if row[0] in ('COMMITTED_PENDING_ACK', 'COMMITTED') and row[2] is not None:
            status = 'COMMITTED'
        elif row[1] == _binding(db) and row[0] in ('PREPARED', 'DISPATCH_PENDING', 'NOT_COMMITTED'):
            status = 'NOT_COMMITTED'
        else:
            return {'status': 'UNKNOWN'}
        db.execute('UPDATE cart_edit_dispatch_v1 SET state=?,updated_at=? WHERE user_id=? AND operation_id=?',
                   (status, int(time.time()), uid, operation_id))
        return {'status': status, 'operation_id': operation_id, 'result_cart_version': row[2], 'result_quantity': row[3]}
