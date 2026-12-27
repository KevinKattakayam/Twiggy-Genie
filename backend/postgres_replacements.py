"""PostgreSQL-authoritative, explicit customer review of whole-item replacements.

A review is not checkout authority. Both creation and application lock the same
recovery, credential, profile, catalog, and cart rows as normal commerce. The
application transaction verifies the full basket again and changes it once.
"""
from collections import Counter
from hashlib import sha256
import json
import secrets
from backend import allocation_verifier, commerce, postgres_app_storage as store, proposals
from backend.postgres_workflow_pilot import connection, transaction


def _hash(value):
    return sha256(store._json(value).encode()).hexdigest()


def _session(sid):
    if not isinstance(sid,str) or not 1<=len(sid)<=200:raise store.Rejected('Session unavailable.')
    return sha256(sid.encode()).hexdigest()


def review_edit(uid,digest,sid,target,expected,operation,quantity):
    """Prepare an explicit, version-bound quantity/removal review."""
    if (not isinstance(target,str) or not 1<=len(target)<=120 or type(expected) is not int or expected<0
        or operation not in ('set','remove') or (operation=='set' and (type(quantity) is not int or not 1<=quantity<=20))
        or (operation=='remove' and quantity is not None)):
        raise store.Rejected('Invalid cart change.')
    session=_session(sid);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);user=store._auth(db,uid,digest);generation,revision,_,catalog=store._catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row or int(row[0][0])!=expected:raise store.Rejected('Cart version changed.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        conf=store._conf(expected,row[0][1]);items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        if target not in items:raise store.Rejected('Choose a current cart item.')
        original=items[target];changed=dict(items)
        if operation=='remove':del changed[target];new_quantity=0
        else:
            if quantity==original:raise store.Rejected('Choose a different quantity.')
            changed[target]=quantity;new_quantity=quantity
        try:before=commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as error:before=commerce.cart_for_review(user,conf,items,catalog,error)
        try:after=commerce.snapshot(user,conf,changed,catalog,require_items=False)
        except commerce.Rejected as error:
            if new_quantity>original:raise
            after=commerce.cart_for_review(user,conf,changed,catalog,error)
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0]);ident=secrets.token_urlsafe(24)
        db.params('''INSERT INTO twiggy_app_v1.reviewed_replacements_v1
         (proposal_id,user_id,session_hash,token_hash,recovery_epoch,catalog_generation,catalog_revision,cart_version,profile_hash,before_items,after_items,reviewed_snapshot,expires_at,state,proposal_kind,review_intent)
         VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11::jsonb,$12::jsonb,$13,'PREPARED','cart_edit',$14::jsonb)''',
         (ident,uid,session,digest,epoch,generation,revision,expected,_hash(user),store._json(items),store._json(changed),store._json(after),now+300,store._json({'target':target,'operation':operation,'quantity':quantity})))
        db.params('''INSERT INTO twiggy_app_v1.replacement_workflow_v1
         (workflow_id,user_id,session_hash,token_hash,recovery_epoch,deadline,state,proposal_id)
         VALUES($1,$2,$3,$4,$5,$6,'ACTIVE',$1)''',(ident,uid,session,digest,epoch,now+300))
        return {'status':'RECONCILIATION_REQUIRED' if after.get('checkout_ready') is False else 'FEASIBLE','search_complete':True,
                'proposals':[{'proposal_id':ident,'review':{'kind':'cart_edit','before':before,'snapshot':after,'approval_required':True,
                    'cart_change':{'dish_id':target,'operation':operation,'before_quantity':original,'after_quantity':new_quantity}}}]}


def review(uid,digest,sid,target,expected,filters):
    if (not isinstance(target,str) or not 1<=len(target)<=120 or type(expected) is not int or expected<0
        or not isinstance(filters,dict) or set(filters)-{'lower_price','lower_spice','cuisine'}
        or any(type(filters.get(k,False)) is not bool for k in ('lower_price','lower_spice'))
        or not isinstance(filters.get('cuisine',''),str) or len(filters.get('cuisine',''))>120):
        raise store.Rejected('Invalid replacement request.')
    session=_session(sid);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);user=store._auth(db,uid,digest);generation,revision,_,catalog=store._catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row or int(row[0][0])!=expected:raise store.Rejected('Cart version changed.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        conf=store._conf(expected,row[0][1])
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        if target not in items:raise store.Rejected('Choose a current cart item to replace.')
        counts=Counter(d['id'] for r in catalog for d in r['dishes'])
        indexed={d['id']:(r,d) for r in catalog for d in r['dishes'] if counts[d['id']]==1}
        if target not in indexed:raise store.Rejected('Current item is unavailable for comparison.')
        old=indexed[target][1]; old_price=old.get('price_paise'); old_spice=old.get('spice_level')
        missing=(filters.get('lower_price') and (type(old_price) is not int or old_price<0)) or (filters.get('lower_spice') and (type(old_spice) is not int or not 1<=old_spice<=5))
        eligible=sorted(((r,d) for r in catalog if r.get('open') is True and r.get('city','').casefold()==user['city'].casefold()
            for d in r['dishes'] if d.get('available') is True and d['id']!=target and counts[d['id']]==1),key=lambda pair:pair[1]['id'])
        candidates=eligible[:proposals.targeted_candidate_limit()]; choices=[]; checked=0
        unknown=bool(missing) or any(n>1 for n in counts.values()) or any(
            r.get('city','').casefold()==user['city'].casefold() and (r.get('open') is None or any(d.get('available') is None for d in r['dishes'])) for r in catalog)
        try:before=commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as error:before=commerce.cart_for_review(user,conf,items,catalog,error)
        if not missing:
            for restaurant,dish in candidates:
                if filters.get('cuisine'):
                    cuisine=restaurant.get('cuisine')
                    if not isinstance(cuisine,str):unknown=True;continue
                    if cuisine.casefold()!=filters['cuisine'].strip().casefold():continue
                price=dish.get('price_paise');spice=dish.get('spice_level')
                if filters.get('lower_price'):
                    if type(price) is not int or price<0:unknown=True;continue
                    if price>=old_price:continue
                if filters.get('lower_spice'):
                    if type(spice) is not int or not 1<=spice<=5:unknown=True;continue
                    if spice>=old_spice:continue
                changed=dict(items);quantity=changed.pop(target);changed[dish['id']]=changed.get(dish['id'],0)+quantity
                ordered=sorted(changed.items());checked+=1
                verification=allocation_verifier.verify(user,conf,catalog,[{'quantity':q,'requirements':{}} for _,q in ordered],[key for key,_ in ordered])
                if verification['status']=='UNKNOWN':unknown=True;continue
                if verification['status']!='VERIFIED':continue
                try:snapshot=commerce.snapshot(user,conf,changed,catalog)
                except commerce.Rejected:continue
                if snapshot['total_paise']!=verification['subtotal_paise']:unknown=True;continue
                choices.append((snapshot['total_paise'],dish['id'],changed,snapshot,verification))
        choices.sort(key=lambda c:(c[0],c[1]));complete=len(eligible)<=len(candidates) and len(choices)<=5
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0]); result=[]
        for _,candidate,changed,snapshot,verification in choices[:5]:
            ident=secrets.token_urlsafe(24)
            db.params('''INSERT INTO twiggy_app_v1.reviewed_replacements_v1
             (proposal_id,user_id,session_hash,token_hash,recovery_epoch,catalog_generation,catalog_revision,cart_version,profile_hash,before_items,after_items,reviewed_snapshot,expires_at,state,review_intent)
             VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11::jsonb,$12::jsonb,$13,'PREPARED',$14::jsonb)''',
             (ident,uid,session,digest,epoch,generation,revision,expected,_hash(user),store._json(items),store._json(changed),store._json(snapshot),now+300,store._json({'target':target,'filters':filters})))
            db.params('''INSERT INTO twiggy_app_v1.replacement_workflow_v1
             (workflow_id,user_id,session_hash,token_hash,recovery_epoch,deadline,state,proposal_id)
             VALUES($1,$2,$3,$4,$5,$6,'ACTIVE',$1)''',(ident,uid,session,digest,epoch,now+300))
            result.append({'proposal_id':ident,'review':{'kind':'repair','before':before,'snapshot':snapshot,'verification':verification,
                'targeted_replacement':{'target_dish_id':target,'candidate_dish_id':candidate,'preferences':filters},'approval_required':True}})
        return {'status':'FEASIBLE' if choices else 'UNKNOWN' if unknown or not complete else 'INFEASIBLE',
                'checked':checked,'search_complete':complete,'missing_evidence':unknown,'proposals':result}


def acquire(uid,digest,sid,ident):
    """Acquire an owner-bound short lease, incrementing its monotonic fence."""
    if not isinstance(ident,str) or not 16<=len(ident)<=120:raise store.Rejected('Invalid review.')
    session=_session(sid);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        rows=db.params('''SELECT session_hash,token_hash,recovery_epoch,fence,lease_expires_at,deadline,state
          FROM twiggy_app_v1.replacement_workflow_v1 WHERE workflow_id=$1 AND user_id=$2 FOR UPDATE''',(ident,uid))
        if not rows:raise store.Rejected('Workflow unavailable.')
        sh,token,stored_epoch,fence,lease_expiry,deadline,state=rows[0]
        if sh!=session or token!=digest or int(stored_epoch)!=epoch:raise store.Rejected('Workflow authority changed.')
        if state=='APPLIED':return {'status':'APPLIED'}
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        if state!='ACTIVE' or float(deadline)<=now:raise store.Rejected('Workflow is no longer active.')
        if lease_expiry is not None and float(lease_expiry)>now:raise store.Rejected('Review is in progress; check its outcome.')
        lease=secrets.token_urlsafe(24);fence=int(fence)+1
        db.params('''UPDATE twiggy_app_v1.replacement_workflow_v1 SET revision=revision+1,fence=$2,
          lease_hash=$3,lease_expires_at=$4 WHERE workflow_id=$1''',(ident,fence,sha256(lease.encode()).hexdigest(),min(now+15,float(deadline))))
        return {'status':'LEASED','lease':lease,'fence':fence}


def renew(uid,digest,sid,ident,lease):
    """Renew only the current unexpired owner/session lease."""
    session=_session(sid);dsn,epoch=store._settings()
    if not isinstance(lease,dict) or lease.get('status')!='LEASED' or type(lease.get('fence')) is not int or not isinstance(lease.get('lease'),str):raise store.Rejected('Invalid workflow lease.')
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        rows=db.params('''SELECT session_hash,token_hash,recovery_epoch,fence,lease_hash,lease_expires_at,deadline,state
          FROM twiggy_app_v1.replacement_workflow_v1 WHERE workflow_id=$1 AND user_id=$2 FOR UPDATE''',(ident,uid))
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        if not rows:raise store.Rejected('Workflow unavailable.')
        sh,token,stored_epoch,fence,hashed,expires,deadline,state=rows[0]
        if (sh!=session or token!=digest or int(stored_epoch)!=epoch or state!='ACTIVE' or int(fence)!=lease['fence']
            or hashed!=sha256(lease['lease'].encode()).hexdigest() or expires is None or float(expires)<=now or float(deadline)<=now):
            raise store.Rejected('Workflow lease expired or was fenced.')
        db.params('UPDATE twiggy_app_v1.replacement_workflow_v1 SET revision=revision+1,lease_expires_at=$2 WHERE workflow_id=$1',(ident,min(now+15,float(deadline))))
        return lease



def verify_locked_lease(fence,hashed,expires,deadline,state,lease,now):
    """Validate a lease after its workflow row is locked by the effect transaction."""
    if (not isinstance(lease,dict) or lease.get('status')!='LEASED' or type(lease.get('fence')) is not int
        or not isinstance(lease.get('lease'),str) or state!='ACTIVE' or int(fence)!=lease['fence']
        or hashed!=sha256(lease['lease'].encode()).hexdigest() or expires is None
        or float(expires)<=now or float(deadline)<=now):
        raise store.Rejected('Workflow lease expired or was fenced.')


def apply(uid,digest,sid,ident,lease):
    if not isinstance(ident,str) or not 16<=len(ident)<=120:raise store.Rejected('Invalid review.')
    session=_session(sid);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);user=store._auth(db,uid,digest);generation,revision,_,catalog=store._catalog(db)
        cart=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not cart:raise store.Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        rows=db.params('''SELECT session_hash,token_hash,recovery_epoch,catalog_generation,catalog_revision,cart_version,profile_hash,
             before_items::text,after_items::text,reviewed_snapshot::text,expires_at,state,result_version,proposal_kind
             FROM twiggy_app_v1.reviewed_replacements_v1 WHERE proposal_id=$1 AND user_id=$2 FOR UPDATE''',(ident,uid))
        if not rows:raise store.Rejected('Review unavailable.')
        sh,token,stored_epoch,gen,rev,version,profile,before_raw,after_raw,snapshot_raw,expires,state,result_version,kind=rows[0]
        if kind not in ('replacement','cart_edit'):raise store.Rejected('Review type unavailable.')
        if sh!=session or token!=digest or int(stored_epoch)!=epoch:raise store.Rejected('Review authority changed.')
        workflows=db.params('''SELECT session_hash,token_hash,recovery_epoch,fence,lease_hash,lease_expires_at,deadline,state
          FROM twiggy_app_v1.replacement_workflow_v1 WHERE workflow_id=$1 AND user_id=$2 FOR UPDATE''',(ident,uid))
        if not workflows:raise store.Rejected('Workflow unavailable.')
        wsh,wtoken,wepoch,wfence,whash,wexpires,wdeadline,wstate=workflows[0]
        if wsh!=session or wtoken!=digest or int(wepoch)!=epoch:raise store.Rejected('Workflow authority changed.')
        if state=='APPLIED' and wstate=='APPLIED':return {'status':'OK','replayed':True,'result_cart_version':int(result_version)}
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        verify_locked_lease(wfence,whash,wexpires,wdeadline,wstate,lease,now)
        if state!='PREPARED' or float(expires)<=now or (gen,int(rev),int(version),profile)!=(generation,revision,int(cart[0][0]),_hash(user)):
            raise store.Rejected('Review is stale. Request a new review.')
        before=json.loads(before_raw);after=json.loads(after_raw);snapshot=json.loads(snapshot_raw)
        current={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        if current!=before:raise store.Rejected('Cart changed. Request a new review.')
        conf=store._conf(int(version),cart[0][1])
        try:verified=commerce.snapshot(user,conf,after,catalog,require_items=False)
        except commerce.Rejected as error:
            changed=[key for key in set(before)|set(after) if before.get(key)!=after.get(key)]
            if kind!='cart_edit' or len(changed)!=1 or after.get(changed[0],0)>=before.get(changed[0],0):raise
            verified=commerce.cart_for_review(user,conf,after,catalog,error)
        if verified!=snapshot:raise store.Rejected('Reviewed facts changed.')
        db.params('DELETE FROM twiggy_app_v1.cart_items WHERE user_id=$1',(uid,))
        for dish,quantity in sorted(after.items()):db.params('INSERT INTO twiggy_app_v1.cart_items(user_id,dish_id,quantity) VALUES($1,$2,$3)',(uid,dish,quantity))
        db.params('UPDATE twiggy_app_v1.carts SET version=version+1 WHERE user_id=$1',(uid,))
        db.params("UPDATE twiggy_app_v1.reviewed_replacements_v1 SET state='APPLIED',result_version=$2 WHERE proposal_id=$1",(ident,int(version)+1))
        db.params("UPDATE twiggy_app_v1.replacement_workflow_v1 SET state='APPLIED',revision=revision+1,lease_hash=NULL,lease_expires_at=NULL WHERE workflow_id=$1",(ident,))
        return {'status':'OK','replayed':False,'result_cart_version':int(version)+1}


def decline(uid,digest,sid,ident):
    session=_session(sid);dsn,epoch=store._settings()
    with connection(dsn) as db,transaction(db):
        store._guard(db,epoch);store._auth(db,uid,digest)
        rows=db.params("UPDATE twiggy_app_v1.reviewed_replacements_v1 SET state='DECLINED' WHERE proposal_id=$1 AND user_id=$2 AND session_hash=$3 AND token_hash=$4 AND recovery_epoch=$5 AND state='PREPARED' RETURNING proposal_id",(ident,uid,session,digest,epoch))
        if not rows:raise store.Rejected('Review unavailable.')
        workflow=db.params("UPDATE twiggy_app_v1.replacement_workflow_v1 SET state='CANCELLED',revision=revision+1,fence=fence+1,lease_hash=NULL,lease_expires_at=NULL WHERE workflow_id=$1 AND user_id=$2 AND session_hash=$3 AND token_hash=$4 AND recovery_epoch=$5 AND state='ACTIVE' RETURNING workflow_id",(ident,uid,session,digest,epoch))
        if not workflow:raise store.Rejected('Workflow unavailable.')
        return {'status':'OK','message':'No changes made.'}
