"""Unsigned SQLite checkout evidence verified against separate operation records."""
from hashlib import sha256
import json
import sqlite3

from backend import commerce, decision_receipt


def record(db, uid, order_id, confirmation_hash, snapshot, catalog_binding, acknowledgement):
    """Capture only the necessary references while the placement is committing."""
    if not db.in_transaction:
        raise ValueError('Checkout evidence requires a transaction.')
    placement = db.execute(
        "SELECT event_id,created_at FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=1 AND kind='PLACED'",
        (order_id, uid),
    ).fetchone()
    if placement is None:
        raise commerce.Rejected('Placement event evidence is unavailable.')
    intent = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone():
        intent = db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?', (uid,)).fetchone()
    evidence = {
        'confirmation_hash': confirmation_hash,
        'snapshot_sha256': decision_receipt.digest(snapshot),
        'cart_version': snapshot['cart_version'],
        'catalog_revision': catalog_binding,
        'placement': {'event_id': placement[0], 'recorded_at': placement[1]},
        'meal_intent': {'revision': intent[0], 'sha256': decision_receipt.digest(json.loads(intent[1]))} if intent else None,
        'high_value_total_acknowledged_paise': acknowledgement if snapshot['total_paise'] > commerce.HIGH_VALUE_PAISE else None,
    }
    db.execute('INSERT INTO checkout_decision_evidence_v1 VALUES(?,?,?)', (order_id, uid, commerce.canonical(evidence)))


def _totals_match(snapshot):
    items = snapshot['items']
    seen = set()
    total = 0
    portions = 0
    for item in items:
        dish = item['dish_id']
        quantity = item['quantity']
        paise = item['unit_price_paise']
        if (not isinstance(dish, str) or not dish or dish in seen or type(quantity) is not int
                or quantity < 1 or type(paise) is not int or paise < 0):
            return False
        seen.add(dish)
        total += quantity * paise
        portions += quantity
    constraints = snapshot['constraints']
    limit = constraints['budget_paise']
    per_item = constraints['per_item_budget_paise']
    return (1 <= portions <= 20 and type(snapshot['total_paise']) is int
            and type(snapshot['subtotal_paise']) is int and total == snapshot['total_paise'] == snapshot['subtotal_paise']
            and type(limit) is int and 0 <= total <= limit
            and (per_item is None or (type(per_item) is int
                                      and all(item['unit_price_paise'] <= per_item for item in items))))


def inspect(db, uid, order_id):
    """Match order, consumed preview, catalog binding, exact total and events."""
    basis = {'authenticity': 'NOT_ESTABLISHED', 'authorization': 'NOT_GRANTED'}
    try:
        row = db.execute('SELECT user_id,facts FROM checkout_decision_evidence_v1 WHERE order_id=?', (order_id,)).fetchone()
        if row is None:
            return {**basis, 'status': 'NOT_CAPTURED'}
        if row[0] != uid:
            return {**basis, 'status': 'INCONSISTENT_EVIDENCE'}
        evidence = json.loads(row[1])
        linked = db.execute(
            """SELECT o.confirmation_hash,o.snapshot,o.placed_at,o.cancelled_at,c.snapshot,c.consumed,c.expires_at,
                      r.generation,r.revision
               FROM orders o JOIN confirmations c ON c.token_hash=o.confirmation_hash AND c.user_id=o.user_id
               JOIN confirmation_catalog_revisions r ON r.token_hash=c.token_hash
               WHERE o.id=? AND o.user_id=?""", (order_id, uid),
        ).fetchone()
        if linked is None:
            return {**basis, 'status': 'OPERATION_EVIDENCE_MISSING'}
        reference, raw, placed, cancelled, preview, consumed, expires, generation, revision = linked
        snapshot = json.loads(raw)
        binding = {'generation': generation, 'revision': revision}
        high_value = snapshot['total_paise'] > commerce.HIGH_VALUE_PAISE
        acknowledgement = evidence['high_value_total_acknowledged_paise']
        if (reference != evidence['confirmation_hash'] or raw != preview or consumed != 1 or placed >= expires
                or binding != evidence['catalog_revision']
                or sha256(raw.encode('utf-8')).hexdigest() != evidence['snapshot_sha256']
                or type(snapshot['cart_version']) is not int or snapshot['cart_version'] != evidence['cart_version']
                or not _totals_match(snapshot)
                or (high_value and (type(acknowledgement) is not int or acknowledgement != snapshot['total_paise']))
                or (not high_value and acknowledgement is not None)):
            return {**basis, 'status': 'INCONSISTENT_EVIDENCE'}
        events = db.execute(
            'SELECT event_id,user_id,sequence,kind,created_at FROM order_lifecycle_outbox_v1 WHERE order_id=? ORDER BY sequence',
            (order_id,),
        ).fetchall()
        if not events or evidence['placement'] != {'event_id': events[0][0], 'recorded_at': placed}:
            return {**basis, 'status': 'OPERATION_EVIDENCE_MISSING'}
        expected = [(uid, 1, 'PLACED', placed)]
        if cancelled is not None:
            if cancelled < placed:
                return {**basis, 'status': 'INCONSISTENT_EVIDENCE'}
            expected.append((uid, 2, 'CANCELLED', cancelled))
        if [event[1:] for event in events] != expected:
            return {**basis, 'status': 'OPERATION_EVIDENCE_MISSING'}
        intent = evidence['meal_intent']
        if intent is not None:
            current = db.execute('SELECT revision,state FROM meal_intents WHERE user_id=?', (uid,)).fetchone()
            if current is not None and current[0] == intent['revision'] and decision_receipt.digest(json.loads(current[1])) != intent['sha256']:
                return {**basis, 'status': 'INCONSISTENT_EVIDENCE'}
        return {**basis, 'status': 'VERIFIED_AGAINST_REVIEWED_CHECKOUT', 'cart_version': snapshot['cart_version'],
                'catalog_revision': binding, 'meal_intent_revision': intent['revision'] if intent else None,
                'approval': 'EXACT_TOTAL_ACKNOWLEDGED' if high_value else 'CONFIRMATION_CONSUMED',
                'execution': 'CANCELLED' if cancelled is not None else 'PLACED'}
    except (KeyError, TypeError, ValueError, OverflowError):
        return {**basis, 'status': 'INCONSISTENT_EVIDENCE'}
    except sqlite3.DatabaseError:
        return {**basis, 'status': 'OPERATION_EVIDENCE_MISSING'}
