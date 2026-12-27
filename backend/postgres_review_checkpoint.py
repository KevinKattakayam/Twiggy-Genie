"""Durable owner-scoped review intent, never an approval or mutation authority.

Continuation fences the original review under the same cart and workflow locks
used by application, then generates a new review against current facts.
"""
import json
import os
import secrets
from backend import postgres_app_storage as store, postgres_replacements as reviews
from backend.postgres_workflow_pilot import connection, transaction


def _limit(name, default, low, high):
    try:
        value=int(os.environ.get(name, str(default)))
        if not low <= value <= high: raise ValueError()
        return value
    except (TypeError, ValueError):
        raise store.StorageUnavailable('Invalid saved-review configuration.') from None


def _now(db):
    return float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])


def _key(ident, revision):
    if not isinstance(ident,str) or not 16<=len(ident)<=120 or type(revision) is not int or revision<1:
        raise store.Rejected('Saved review unavailable.')


def capture(uid,digest,sid,kind,proposal_id):
    if kind not in ('cart_edit','targeted_repair') or not isinstance(proposal_id,str) or not 16<=len(proposal_id)<=120:
        raise store.Rejected('Review cannot be saved.')
    ttl=_limit('TWIGGY_POSTGRES_REVIEW_CHECKPOINT_TTL_SECONDS',1800,60,86400)
    limit=_limit('TWIGGY_POSTGRES_REVIEW_CHECKPOINT_LIMIT',64,1,256)
    session=reviews._session(sid);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest,profile_write=True)
        rows=db.params('''SELECT proposal_kind,review_intent::text,catalog_generation,catalog_revision,cart_version,profile_hash
          FROM twiggy_app_v1.reviewed_replacements_v1 WHERE proposal_id=$1 AND user_id=$2 AND session_hash=$3
          AND token_hash=$4 AND recovery_epoch=$5 AND state='PREPARED' AND expires_at>EXTRACT(EPOCH FROM clock_timestamp()) FOR UPDATE''',
          (proposal_id,uid,session,digest,epoch))
        if not rows:raise store.Rejected('Review unavailable.')
        proposal_kind,intent,generation,revision,version,profile=rows[0]
        if intent is None or (kind=='cart_edit') != (proposal_kind=='cart_edit') or proposal_kind not in ('cart_edit','replacement'):
            raise store.Rejected('This earlier review cannot be saved. Request a new review.')
        db.params("DELETE FROM twiggy_app_v1.review_checkpoints_v1 WHERE user_id=$1 AND (state='CLOSED' OR expires_at<=EXTRACT(EPOCH FROM clock_timestamp()))",(uid,))
        count=db.params('SELECT count(*) FROM twiggy_app_v1.review_checkpoints_v1 WHERE user_id=$1',(uid,))
        if int(count[0][0])>=limit:raise store.Rejected('Too many saved reviews.')
        now=_now(db);ident=secrets.token_urlsafe(24)
        db.params('''INSERT INTO twiggy_app_v1.review_checkpoints_v1
          (checkpoint_id,user_id,source_proposal_id,kind,intent,recovery_epoch,catalog_generation,catalog_revision,cart_version,profile_hash,state,created_at,expires_at)
          VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9,$10,'ACTIVE',$11,$12)''',
          (ident,uid,proposal_id,kind,intent,epoch,generation,revision,version,profile,now,now+ttl))
        return {'checkpoint_id':ident,'revision':1,'expires_at':now+ttl}


def list_owner(uid,digest):
    limit=_limit('TWIGGY_POSTGRES_REVIEW_CHECKPOINT_LIMIT',64,1,256);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        rows=db.params("""SELECT checkpoint_id,revision,kind,created_at,expires_at FROM twiggy_app_v1.review_checkpoints_v1
          WHERE user_id=$1 AND recovery_epoch=$2 AND state IN ('ACTIVE','FENCED') AND expires_at>EXTRACT(EPOCH FROM clock_timestamp())
          ORDER BY created_at DESC LIMIT $3""",(uid,epoch,limit))
        return [{'checkpoint_id':r[0],'revision':int(r[1]),'kind':r[2],'created_at':float(r[3]),'expires_at':float(r[4])} for r in rows]


def prepare(uid,digest,ident,revision):
    """Fence the old worker before a fresh review; never dispatch its old action."""
    _key(ident,revision);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);user=store._auth(db,uid,digest);generation,catalog_revision,_,_=store._catalog(db)
        cart=db.params('SELECT version FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not cart:raise store.Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        rows=db.params('''SELECT source_proposal_id,kind,intent::text,catalog_generation,catalog_revision,cart_version,profile_hash,state
          FROM twiggy_app_v1.review_checkpoints_v1 WHERE checkpoint_id=$1 AND user_id=$2 AND revision=$3 AND recovery_epoch=$4
          AND state IN ('ACTIVE','FENCED') AND expires_at>EXTRACT(EPOCH FROM clock_timestamp()) FOR UPDATE''',(ident,uid,revision,epoch))
        if not rows:raise store.Rejected('Saved review unavailable or expired.')
        source,kind,intent,oldgen,oldrev,oldversion,oldprofile,state=rows[0]
        source_rows=db.params('SELECT state FROM twiggy_app_v1.reviewed_replacements_v1 WHERE proposal_id=$1 AND user_id=$2 FOR UPDATE',(source,uid))
        flow=db.params('SELECT state FROM twiggy_app_v1.replacement_workflow_v1 WHERE workflow_id=$1 AND user_id=$2 FOR UPDATE',(source,uid))
        if not source_rows or not flow:raise store.Rejected('Earlier review outcome unavailable; inspect the cart.')
        if state=='ACTIVE':
            if source_rows[0][0]!='PREPARED' or flow[0][0]!='ACTIVE':
                raise store.Rejected('Earlier review was processed; inspect the cart.')
            db.params("UPDATE twiggy_app_v1.reviewed_replacements_v1 SET state='DECLINED' WHERE proposal_id=$1",(source,))
            db.params("""UPDATE twiggy_app_v1.replacement_workflow_v1 SET state='CANCELLED',revision=revision+1,
                fence=fence+1,lease_hash=NULL,lease_expires_at=NULL WHERE workflow_id=$1""",(source,))
            db.params("UPDATE twiggy_app_v1.review_checkpoints_v1 SET state='FENCED' WHERE checkpoint_id=$1",(ident,))
        elif source_rows[0][0]!='DECLINED' or flow[0][0]!='CANCELLED':
            raise store.Rejected('Earlier review outcome unavailable; inspect the cart.')
        try: parsed=json.loads(intent)
        except (TypeError,ValueError): raise store.Rejected('Saved review is invalid.') from None
        if not isinstance(parsed,dict):raise store.Rejected('Saved review is invalid.')
        return {'kind':kind,'intent':parsed,'cart_version':int(cart[0][0]),
          'state_changed':(oldgen,int(oldrev),int(oldversion),oldprofile)!=(generation,catalog_revision,int(cart[0][0]),reviews._hash(user))}


def close(uid,digest,ident,revision):
    _key(ident,revision);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        rows=db.params("""UPDATE twiggy_app_v1.review_checkpoints_v1 SET state='CLOSED',revision=revision+1
          WHERE checkpoint_id=$1 AND user_id=$2 AND revision=$3 AND recovery_epoch=$4 AND state IN ('ACTIVE','FENCED')
          AND expires_at>EXTRACT(EPOCH FROM clock_timestamp()) RETURNING checkpoint_id""",(ident,uid,revision,epoch))
        if not rows:raise store.Rejected('Saved review changed or expired.')
