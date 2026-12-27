"""Unsigned, bounded allocation evidence; not an authorization or signature."""
from copy import deepcopy
from hashlib import sha256
from collections import Counter
import time
import json
from backend import allocation_verifier, catalog_revision, commerce

MAX_RECEIPTS_PER_OWNER=100
MAX_RECEIPT_BYTES=100000


def setup(db):
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    db.execute('''CREATE TABLE IF NOT EXISTS allocation_receipts_v1 (
        receipt_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
        content TEXT NOT NULL, created_at INTEGER NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS allocation_receipts_v1_owner ON allocation_receipts_v1(owner_id)')


def receipt_identity(uid,payload):
    if 'bindings' in payload:
        # The server's receipt reference commits to all evidence, including
        # factual changes that leave feasibility and the subtotal unchanged.
        facts = {key: value for key, value in payload.items() if key != 'created_at_unix'}
        return digest({'version': 2, 'owner': uid, 'facts': facts})
    return digest({'version':1,'owner':uid,'intent_revision':payload['intent_revision'],
                   'state_fingerprint':payload['state_fingerprint'],'assignment':payload['assignment']})


def store(db,uid,receipt):
    """Idempotent bounded storage. Caller must hold a serialized write transaction.

    The digest and identity checks detect inconsistency, not privileged tampering."""
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    setup(db);payload=receipt['payload']
    if not db.in_transaction:raise ValueError('Receipt creation requires an active transaction.')
    identity=receipt_identity(uid,payload)
    existing=db.execute('SELECT content FROM allocation_receipts_v1 WHERE receipt_id=? AND owner_id=?',(identity,uid)).fetchone()
    if existing:return identity,load(db,uid,identity)
    if db.execute('SELECT count(*) FROM allocation_receipts_v1 WHERE owner_id=?',(uid,)).fetchone()[0]>=MAX_RECEIPTS_PER_OWNER:
        raise ValueError('Receipt retention limit reached.')
    content=commerce.canonical(receipt)
    if len(content.encode('utf-8'))>MAX_RECEIPT_BYTES:raise ValueError('Receipt exceeds size limit.')
    db.execute('INSERT INTO allocation_receipts_v1(receipt_id,owner_id,content,created_at) VALUES(?,?,?,?)',
               (identity,uid,content,payload['created_at_unix']))
    return identity,receipt


def load(db,uid,identity):
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    setup(db)
    if not isinstance(identity,str) or len(identity)!=64 or any(c not in '0123456789abcdef' for c in identity):
        raise ValueError('Invalid receipt identity.')
    row=db.execute('SELECT content,created_at FROM allocation_receipts_v1 WHERE receipt_id=? AND owner_id=?',(identity,uid)).fetchone()
    if not row:raise ValueError('Receipt unavailable.')
    if len(row[0].encode('utf-8'))>MAX_RECEIPT_BYTES:raise ValueError('Stored receipt exceeds size limit.')
    try:
        receipt=json.loads(row[0])
        if receipt_identity(uid,receipt['payload'])!=identity:raise ValueError('Stored receipt identity mismatch.')
        if receipt['payload'].get('owner',uid)!=uid:raise ValueError('Stored receipt owner mismatch.')
        if receipt['payload'].get('created_at_unix')!=row[1]:raise ValueError('Stored receipt timestamp mismatch.')
        return receipt
    except (KeyError,TypeError,json.JSONDecodeError):
        raise ValueError('Invalid stored receipt.') from None


def digest(payload):
    return sha256(commerce.canonical(payload).encode('utf-8')).hexdigest()


def _selected_catalog(catalog, assignment):
    selected = set(assignment.values())
    evidence = []
    for restaurant in catalog:
        dishes = [deepcopy(dish) for dish in restaurant['dishes'] if dish['id'] in selected]
        if dishes:
            evidence.append({**deepcopy(restaurant), 'dishes': dishes})
    return evidence


def _policy(user):
    policy = {key: user.get(key) for key in ('diet', 'allergens', 'budget', 'city')}
    return {**policy, 'address': '', 'latitude': None, 'longitude': None}


def _allocation_facts(payload):
    return {key: payload[key] for key in ('owner', 'intent_revision', 'cart_version', 'policy',
                                           'constraints', 'slots', 'assignment', 'catalog_evidence',
                                           'food_subtotal_paise')} | {
        key: payload['bindings'][key] for key in ('intent_sha256', 'catalog_revision', 'cart_items_sha256')
    }


def record_allocation_outcome(db, uid, proposal_hash, proposal, user, conf, catalog, checked):
    """Commit evidence of the reviewed allocation in the proposal transaction."""
    if not db.in_transaction:
        raise ValueError('Allocation outcome requires a transaction.')
    revision = catalog_revision.current(db)
    if revision is None:
        # Existing supported workflows without revision evidence can still
        # commit. Their execution will not be attested by a bound receipt.
        return
    outcome_binding = {
        'owner': uid,
        'intent_revision': proposal['meal_revision'],
        'cart_version': conf['version'],
        'policy': _policy(user),
        'constraints': conf,
        'slots': proposal['meal_state']['slots'],
        'assignment': proposal['meal_assignment'],
        'catalog_evidence': _selected_catalog(catalog, proposal['meal_assignment']),
        'food_subtotal_paise': checked['total_paise'],
        'bindings': {
            'intent_sha256': digest(proposal['meal_state']),
            'catalog_revision': revision,
            'cart_items_sha256': digest(proposal['items']),
        },
    }
    db.execute('INSERT INTO meal_allocation_outcome_evidence_v1 VALUES(?,?,?)',
               (uid, proposal_hash, digest(_allocation_facts(outcome_binding))))


def _committed_allocation(db, uid, payload):
    """Find the committed operation with exactly the captured decision facts."""
    outcomes = db.execute(
        """SELECT o.proposal_hash,o.proposal_kind,o.original_state_hash,o.recovery_binding,e.facts_sha256
           FROM proposal_operation_outcomes_v1 o JOIN meal_allocation_outcome_evidence_v1 e
             ON e.proposal_hash=o.proposal_hash AND e.user_id=o.user_id
           WHERE o.user_id=? AND o.result_cart_version=?
             AND o.proposal_kind IN ('meal_allocation','meal_repair') LIMIT 2""",
        (uid, payload['cart_version']),
    ).fetchall()
    if len(outcomes) != 1:
        return None
    reference, kind, original, recovery, facts = outcomes[0]
    current_recovery = getattr(db, 'recovery_binding', None)
    if (facts != digest(_allocation_facts(payload))
            or recovery != (commerce.canonical(current_recovery) if current_recovery is not None else None)):
        return None
    return {'proposal_reference': digest({'owner': uid, 'proposal_hash': reference}), 'kind': kind,
            'result_cart_version': payload['cart_version'], 'original_state_hash': original}


def issue(uid,user,conf,catalog,slots,assignment,revision,state_hash,*,db=None,intent_state=None):
    if conf.get('max_eta_minutes') is not None:raise ValueError('Timing receipts are unsupported.')
    if not slots or len(slots)>4 or set(assignment)!={s['id'] for s in slots}:raise ValueError('Invalid assignment.')
    choice=[assignment[s['id']] for s in slots]
    counts=Counter(d['id'] for r in catalog for d in r['dishes'])
    if any(counts.get(d)!=1 for d in choice):raise ValueError('Ambiguous evidence.')
    checked=allocation_verifier.verify(user,conf,catalog,slots,choice)
    if checked['status']!='VERIFIED':raise ValueError('Decision not verified.')
    items={}
    for slot,dish in zip(slots,choice):items[dish]=items.get(dish,0)+slot['quantity']
    actual=commerce.snapshot(user,conf,items,catalog)
    if actual['total_paise']!=checked['subtotal_paise']:raise ValueError('Subtotal mismatch.')
    payload={'version':1,'decision_type':'MEAL_ALLOCATION','owner':uid,'intent_revision':revision,
             'cart_version':conf['version'],'state_fingerprint':state_hash,'policy':_policy(user),
             'constraints':deepcopy(conf),'slots':deepcopy(slots),'assignment':deepcopy(assignment),
             'catalog_evidence':_selected_catalog(catalog, assignment),'food_subtotal_paise':checked['subtotal_paise'],
             'scope':'CAPTURED_SELECTED_CATALOG_FACTS','search_completeness':'NOT_ASSERTED',
             'approval':'NOT_GRANTED','authenticity':'NOT_ESTABLISHED','created_at_unix':int(time.time())}
    if db is not None:
        revision_binding = catalog_revision.current(db)
        if revision_binding is None or intent_state is None:
            raise ValueError('Authoritative revision evidence unavailable.')
        payload['bindings'] = {
            'intent_sha256': digest(intent_state),
            'catalog_revision': revision_binding,
            'cart_items_sha256': digest(commerce.rows(db, uid)),
        }
        payload['bindings']['execution'] = _committed_allocation(db, uid, payload)
    return {'payload':payload,'sha256':digest(payload)}


def verify(receipt,uid,*,current_fingerprint=None):
    """Recompute captured feasibility; digest equality is not authenticity."""
    if not isinstance(receipt,dict) or set(receipt)!={'payload','sha256'}:return {'status':'INVALID_STRUCTURE'}
    payload=receipt['payload']
    if not isinstance(payload,dict) or payload.get('version')!=1 or payload.get('decision_type')!='MEAL_ALLOCATION':
        return {'status':'UNSUPPORTED_SCHEMA'}
    if payload.get('owner')!=uid:return {'status':'OWNER_MISMATCH'}
    try:
        if digest(payload)!=receipt['sha256']:return {'status':'DIGEST_MISMATCH'}
        slots=payload['slots'];assignment=payload['assignment'];catalog=payload['catalog_evidence'];conf=payload['constraints']
        if (conf.get('max_eta_minutes') is not None or not 1<=len(slots)<=4
                or len(assignment) != len(slots) or set(assignment)!={s['id'] for s in slots}):
            return {'status':'UNSUPPORTED_EVIDENCE'}
        choice=[assignment[s['id']] for s in slots]
        counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        if (set(counts) != set(choice) or any(count != 1 for count in counts.values())
                or type(payload['cart_version']) is not int or payload['cart_version'] != conf['version']
                or payload['approval'] != 'NOT_GRANTED' or payload['authenticity'] != 'NOT_ESTABLISHED'):
            return {'status':'INCONSISTENT_EVIDENCE'}
        checked=allocation_verifier.verify(payload['policy'],conf,catalog,slots,choice)
        if checked['status']=='UNKNOWN':return {'status':'UNKNOWN_EVIDENCE'}
        if checked['status']!='VERIFIED' or checked['subtotal_paise']!=payload['food_subtotal_paise']:
            return {'status':'INCONSISTENT_DECISION'}
        freshness=('NOT_CHECKED' if current_fingerprint is None else
                   'CURRENT' if current_fingerprint==payload['state_fingerprint'] else 'STALE')
        return {'status':'VERIFIED_AGAINST_CAPTURED_EVIDENCE','freshness':freshness,
                'authenticity':'NOT_ESTABLISHED','authorization':'NOT_GRANTED'}
    except (KeyError,TypeError,ValueError,OverflowError):return {'status':'INVALID_STRUCTURE'}


def verify_authoritative(db, receipt, uid, *, revision, intent_state, current_fingerprint):
    """Compare a receipt with independent records in the same SQLite snapshot."""
    check = verify(receipt, uid, current_fingerprint=current_fingerprint)
    if check['status'] != 'VERIFIED_AGAINST_CAPTURED_EVIDENCE':
        return check
    payload = receipt['payload']
    bindings = payload.get('bindings')
    if bindings is None:
        return {**check, 'authoritative_binding': 'LEGACY_CAPTURE_ONLY', 'execution': 'NOT_ESTABLISHED'}
    try:
        current_catalog = catalog_revision.current(db)
        catalog_matches = current_catalog is not None and current_catalog == bindings['catalog_revision']
        if catalog_matches and payload['catalog_evidence'] != _selected_catalog(commerce.catalog(db), payload['assignment']):
            raise ValueError('Conflicting catalog facts.')
        if revision == payload['intent_revision'] and (
                bindings['intent_sha256'] != digest(intent_state) or payload['slots'] != intent_state['slots']):
            raise ValueError('Conflicting constraint revision.')
        if not catalog_matches:
            check['freshness'] = 'STALE' if current_catalog is not None else 'UNKNOWN'
        if check['freshness'] == 'CURRENT' and (
                revision != payload['intent_revision']
                or payload['constraints'] != commerce.settings(db, uid)
                or payload['policy'] != _policy(commerce.profile(db, uid))
                or bindings['cart_items_sha256'] != digest(commerce.rows(db, uid))):
            raise ValueError('Conflicting authoritative facts.')
        execution = bindings['execution']
        if execution is not None and execution != _committed_allocation(db, uid, payload):
            return {**check, 'status': 'INCONSISTENT_EVIDENCE',
                    'authoritative_binding': 'CONFLICT', 'execution': 'OUTCOME_EVIDENCE_UNAVAILABLE'}
    except (KeyError, TypeError, ValueError, OverflowError, commerce.Rejected):
        return {**check, 'status': 'INCONSISTENT_EVIDENCE',
                'authoritative_binding': 'CONFLICT', 'execution': 'NOT_ESTABLISHED'}
    binding_status = {'CURRENT': 'CURRENT_STATE_MATCHED', 'STALE': 'HISTORICAL'}.get(check['freshness'], 'UNAVAILABLE')
    return {**check, 'authoritative_binding': binding_status,
            'execution': 'CART_CHANGE_COMMITTED' if execution else 'NOT_ESTABLISHED'}
