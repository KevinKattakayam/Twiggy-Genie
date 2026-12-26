"""Unsigned, bounded allocation evidence; not an authorization or signature."""
from copy import deepcopy
from hashlib import sha256
from collections import Counter
import time
import json
from backend import allocation_verifier,commerce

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
    row=db.execute('SELECT content FROM allocation_receipts_v1 WHERE receipt_id=? AND owner_id=?',(identity,uid)).fetchone()
    if not row:raise ValueError('Receipt unavailable.')
    if len(row[0].encode('utf-8'))>MAX_RECEIPT_BYTES:raise ValueError('Stored receipt exceeds size limit.')
    try:
        receipt=json.loads(row[0])
        if receipt_identity(uid,receipt['payload'])!=identity:raise ValueError('Stored receipt identity mismatch.')
        if receipt['payload'].get('owner',uid)!=uid:raise ValueError('Stored receipt owner mismatch.')
        return receipt
    except (KeyError,TypeError,json.JSONDecodeError):
        raise ValueError('Invalid stored receipt.') from None


def digest(payload):
    return sha256(commerce.canonical(payload).encode('utf-8')).hexdigest()


def issue(uid,user,conf,catalog,slots,assignment,revision,state_hash):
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
    selected=set(choice); evidence=[]
    for restaurant in catalog:
        dishes=[deepcopy(d) for d in restaurant['dishes'] if d['id'] in selected]
        if dishes:evidence.append({**deepcopy(restaurant),'dishes':dishes})
    safe_user={key:user.get(key) for key in ('diet','allergens','budget','city')}
    safe_user.update(address='',latitude=None,longitude=None)
    payload={'version':1,'decision_type':'MEAL_ALLOCATION','owner':uid,'intent_revision':revision,
             'cart_version':conf['version'],'state_fingerprint':state_hash,'policy':safe_user,
             'constraints':deepcopy(conf),'slots':deepcopy(slots),'assignment':deepcopy(assignment),
             'catalog_evidence':evidence,'food_subtotal_paise':checked['subtotal_paise'],
             'scope':'CAPTURED_SELECTED_CATALOG_FACTS','search_completeness':'NOT_ASSERTED',
             'approval':'NOT_GRANTED','authenticity':'NOT_ESTABLISHED','created_at_unix':int(time.time())}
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
        if conf.get('max_eta_minutes') is not None or not 1<=len(slots)<=4 or set(assignment)!={s['id'] for s in slots}:
            return {'status':'UNSUPPORTED_EVIDENCE'}
        choice=[assignment[s['id']] for s in slots]
        counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        if any(counts.get(x)!=1 for x in choice):return {'status':'INCONSISTENT_EVIDENCE'}
        checked=allocation_verifier.verify(payload['policy'],conf,catalog,slots,choice)
        if checked['status']=='UNKNOWN':return {'status':'UNKNOWN_EVIDENCE'}
        if checked['status']!='VERIFIED' or checked['subtotal_paise']!=payload['food_subtotal_paise']:
            return {'status':'INCONSISTENT_DECISION'}
        freshness=('NOT_CHECKED' if current_fingerprint is None else
                   'CURRENT' if current_fingerprint==payload['state_fingerprint'] else 'STALE')
        return {'status':'VERIFIED_AGAINST_CAPTURED_EVIDENCE','freshness':freshness,
                'authenticity':'NOT_ESTABLISHED','authorization':'NOT_GRANTED'}
    except (KeyError,TypeError,ValueError,OverflowError):return {'status':'INVALID_STRUCTURE'}
