"""Request-bound cart admissions using the existing PostgreSQL lease journal.

Only internally dispatched Genie edits carry a lease; ordinary authenticated MCP
clients retain their existing direct transaction and idempotency semantics.
"""
from hashlib import sha256
import re
import secrets
from backend import postgres_app_storage as store, postgres_replacements as leases
from backend.postgres_workflow_pilot import connection, transaction


def _request(operation,dish,quantity,operation_id,expected):
    return sha256(store._json({'operation':operation,'dish_id':dish,'quantity':quantity,
        'operation_id':operation_id,'expected_cart_version':expected}).encode()).hexdigest()


def _prepare(uid,digest,sid,kind,request_hash):
    session=leases._session(sid);dsn,epoch=store._settings();ident=secrets.token_urlsafe(24)
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        db.params('''INSERT INTO twiggy_app_v1.replacement_workflow_v1
          (workflow_id,user_id,session_hash,token_hash,recovery_epoch,deadline,state,operation_kind,request_hash)
          VALUES($1,$2,$3,$4,$5,$6,'ACTIVE',$7,$8)''',
          (ident,uid,session,digest,epoch,now+60,kind,request_hash))
    lease=leases.acquire(uid,digest,sid,ident)
    return {'id':ident,'fence':lease['fence'],'secret':lease['lease']}


def prepare(uid,digest,sid,operation,dish,quantity,operation_id,expected):
    if (operation not in ('add','set','remove') or not isinstance(dish,str) or not 1<=len(dish)<=120
        or type(quantity) is not int or not isinstance(operation_id,str)
        or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id) or type(expected) is not int or expected<0):
        raise store.Rejected('Invalid workflow request.')
    return _prepare(uid,digest,sid,'cart_edit',_request(operation,dish,quantity,operation_id,expected))


def _effect_hash(kind,arguments):
    return sha256(store._json({'operation':kind,'arguments':arguments}).encode()).hexdigest()


def prepare_effect(uid,digest,sid,kind,arguments):
    if kind not in ('preview','placement','cancellation') or not isinstance(arguments,dict):
        raise store.Rejected('Invalid workflow request.')
    return _prepare(uid,digest,sid,kind,_effect_hash(kind,arguments))


def headers(capability):
    return {'X-Twiggy-Workflow-Id':capability['id'],'X-Twiggy-Workflow-Fence':str(capability['fence']),
            'X-Twiggy-Workflow-Lease':capability['secret']}


def validate_effect(db,uid,digest,epoch,capability,kind,arguments):
    """Validate the request and lease under the effect transaction's locks."""
    if not isinstance(capability,dict) or set(capability)!={'id','fence','secret'}:
        raise store.Rejected('Invalid workflow authority.')
    ident,fence,secret=capability['id'],capability['fence'],capability['secret']
    if (not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,120}',ident)
        or not isinstance(fence,str) or not fence.isdecimal() or len(fence)>20
        or not isinstance(secret,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,120}',secret)):
        raise store.Rejected('Invalid workflow authority.')
    rows=db.params('''SELECT token_hash,recovery_epoch,fence,lease_hash,lease_expires_at,deadline,state,operation_kind,request_hash
      FROM twiggy_app_v1.replacement_workflow_v1 WHERE workflow_id=$1 AND user_id=$2 FOR UPDATE''',(ident,uid))
    now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
    if not rows:raise store.Rejected('Workflow unavailable.')
    token,stored_epoch,stored_fence,hashed,expires,deadline,state,stored_kind,request_hash=rows[0]
    expected_hash=(_request(arguments['operation'],arguments['dish_id'],arguments['quantity'],arguments['operation_id'],arguments['expected_cart_version'])
        if kind=='cart_edit' else _effect_hash(kind,arguments))
    if (token!=digest or int(stored_epoch)!=epoch or stored_kind!=kind
        or request_hash!=expected_hash):
        raise store.Rejected('Workflow does not match this operation.')
    leases.verify_locked_lease(stored_fence,hashed,expires,deadline,state,
        {'status':'LEASED','fence':int(fence),'lease':secret},now)
    return ident


def validate(db,uid,digest,epoch,capability,operation,dish,quantity,operation_id,expected):
    """Check a cart lease after the cart write lock is held."""
    return validate_effect(db,uid,digest,epoch,capability,'cart_edit',
        {'operation':operation,'dish_id':dish,'quantity':quantity,
         'operation_id':operation_id,'expected_cart_version':expected})


def complete(db,ident):
    db.params("""UPDATE twiggy_app_v1.replacement_workflow_v1 SET state='APPLIED',revision=revision+1,
      lease_hash=NULL,lease_expires_at=NULL WHERE workflow_id=$1""",(ident,))
