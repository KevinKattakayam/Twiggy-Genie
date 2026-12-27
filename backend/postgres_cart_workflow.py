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


def prepare(uid,digest,sid,operation,dish,quantity,operation_id,expected):
    if (operation not in ('add','set','remove') or not isinstance(dish,str) or not 1<=len(dish)<=120
        or type(quantity) is not int or not isinstance(operation_id,str)
        or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id) or type(expected) is not int or expected<0):
        raise store.Rejected('Invalid workflow request.')
    session=leases._session(sid);dsn,epoch=store._settings();ident=secrets.token_urlsafe(24)
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        db.params('''INSERT INTO twiggy_app_v1.replacement_workflow_v1
          (workflow_id,user_id,session_hash,token_hash,recovery_epoch,deadline,state,operation_kind,request_hash)
          VALUES($1,$2,$3,$4,$5,$6,'ACTIVE','cart_edit',$7)''',
          (ident,uid,session,digest,epoch,now+60,_request(operation,dish,quantity,operation_id,expected)))
    lease=leases.acquire(uid,digest,sid,ident)
    return {'id':ident,'fence':lease['fence'],'secret':lease['lease']}


def headers(capability):
    return {'X-Twiggy-Workflow-Id':capability['id'],'X-Twiggy-Workflow-Fence':str(capability['fence']),
            'X-Twiggy-Workflow-Lease':capability['secret']}


def validate(db,uid,digest,epoch,capability,operation,dish,quantity,operation_id,expected):
    """Call after taking the cart write lock, inside the effect transaction."""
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
    token,stored_epoch,stored_fence,hashed,expires,deadline,state,kind,request_hash=rows[0]
    if (token!=digest or int(stored_epoch)!=epoch or kind!='cart_edit'
        or request_hash!=_request(operation,dish,quantity,operation_id,expected)):
        raise store.Rejected('Workflow does not match this operation.')
    leases.verify_locked_lease(stored_fence,hashed,expires,deadline,state,
        {'status':'LEASED','fence':int(fence),'lease':secret},now)
    return ident


def complete(db,ident):
    db.params("""UPDATE twiggy_app_v1.replacement_workflow_v1 SET state='APPLIED',revision=revision+1,
      lease_hash=NULL,lease_expires_at=NULL WHERE workflow_id=$1""",(ident,))
