"""PostgreSQL application slice. Unsupported domains must stay fail-closed.

All supported transactions lock recovery, credential and user state before
catalog and cart state. Revocation uses the same credential row lock. This is
not an independent disaster-recovery system or a complete application backend.
"""
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import secrets
import time

from backend import commerce, accounts
from backend.postgres_workflow_pilot import connection, transaction, StorageUnavailable


class Rejected(commerce.Rejected): pass


def _settings():
    dsn=os.environ.get('TWIGGY_POSTGRES_DSN','')
    epoch=os.environ.get('TWIGGY_POSTGRES_RECOVERY_EPOCH','')
    if not dsn or not epoch.isdecimal() or int(epoch)<1 or os.environ.get('TWIGGY_RECOVERY_REFERENCE'):
        raise StorageUnavailable('PostgreSQL application configuration unavailable')
    return dsn,int(epoch)


def _json(value):return json.dumps(value,sort_keys=True,separators=(',',':'))


def _guard(db,epoch):
    row=db.static('SELECT epoch,state FROM twiggy_app_v1.recovery WHERE singleton=TRUE FOR SHARE')
    if not row or int(row[0][0])!=epoch or row[0][1]!='READY':raise Rejected('Recovery admission unavailable.')


def _selected_source(source):
    expected=os.environ.get('TWIGGY_CATALOG_SOURCE') or 'synthetic-development-only'
    if source!=expected:raise StorageUnavailable('PostgreSQL catalog source mismatch')


def setup(restaurants, source):
    if not isinstance(source,str) or not source.strip() or len(source)>120:raise StorageUnavailable('Invalid PostgreSQL catalog source')
    dsn,epoch=_settings()
    migrations=Path(__file__).with_name('postgres_migrations')
    with connection(dsn) as db,transaction(db):
        db.static('SELECT pg_advisory_xact_lock(71423,1)')
        for migration in sorted(migrations.glob('*.sql')):
            db.static(migration.read_text())
        db.params("INSERT INTO twiggy_app_v1.recovery(singleton,epoch,state) VALUES(TRUE,$1,'READY') ON CONFLICT DO NOTHING",(epoch,))
        _guard(db,epoch)
        if source=='synthetic-development-only':
            db.params("INSERT INTO twiggy_app_v1.catalog(singleton,generation,revision,source,restaurants) VALUES(TRUE,$1,1,$2,$3::jsonb) ON CONFLICT DO NOTHING",(secrets.token_hex(16),source,_json(restaurants)))
        row=db.static('SELECT source FROM twiggy_app_v1.catalog WHERE singleton=TRUE')
        if not row or row[0][0]!=source:raise StorageUnavailable('PostgreSQL catalog source mismatch')


def catalog_info():
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch)
        row=db.static('''SELECT c.source,p.availability_policy FROM twiggy_app_v1.catalog c
          LEFT JOIN twiggy_app_v1.catalog_provenance_v1 p ON p.singleton=c.singleton AND p.generation=c.generation AND p.revision=c.revision
          WHERE c.singleton=TRUE''')
        if not row:raise StorageUnavailable('PostgreSQL catalog unavailable')
        _selected_source(row[0][0])
        return {'source':row[0][0],'availability_policy':row[0][1]}


def _profile(row):
    return {'id':int(row[0]),'diet':row[1],'allergens':json.loads(row[2]),'city':row[3],
            'budget':int(row[4]),'address':row[5],'latitude':float(row[6]) if row[6] is not None else None,
            'longitude':float(row[7]) if row[7] is not None else None}


def _auth(db,uid,digest,*,profile_write=False):
    rows=db.params('''SELECT u.id,u.diet,u.allergens::text,u.city,u.budget,u.address,u.latitude,u.longitude,t.expires_at
       FROM twiggy_app_v1.tokens t JOIN twiggy_app_v1.users u ON u.id=t.user_id
       WHERE t.token_hash=$1 AND t.user_id=$2 AND NOT t.revoked
       '''+('FOR SHARE OF t FOR UPDATE OF u' if profile_write else 'FOR SHARE OF t,u'),(digest,uid))
    if not rows:raise Rejected('Authorization expired or revoked.')
    # Check expiry after locks are obtained: waiting on a concurrent update
    # must not preserve the caller's earlier clock reading.
    now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
    if rows[0][8] is not None and float(rows[0][8])<=now:
        raise Rejected('Authorization expired or revoked.')
    return _profile(rows[0])


def token_profile(raw):
    if not raw:return None
    dsn,epoch=_settings(); digest=sha256(raw.encode()).hexdigest()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch)
        rows=db.params('SELECT user_id FROM twiggy_app_v1.tokens WHERE token_hash=$1',(digest,))
        if not rows:return None
        try:return _auth(db,int(rows[0][0]),digest)
        except Rejected:return None


def issue_eval(profile):
    token=secrets.token_urlsafe(32);dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch)
        uid=int(db.params('INSERT INTO twiggy_app_v1.users(diet,allergens,city,budget) VALUES($1,$2::jsonb,$3,$4) RETURNING id',(profile.diet,_json(profile.allergens),profile.city,profile.budget))[0][0])
        db.params('INSERT INTO twiggy_app_v1.tokens(token_hash,user_id) VALUES($1,$2)',(sha256(token.encode()).hexdigest(),uid))
        db.params('INSERT INTO twiggy_app_v1.carts(user_id) VALUES($1)',(uid,))
    return token


def signup(body):
    # Atomic duplicate handling avoids user orphans and keeps existing account unchanged.
    salt=secrets.token_bytes(16);key=salt.hex()+':'+accounts.password_key(body.password,salt).hex()
    p=body.profile;dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch)
        db.params('SELECT pg_advisory_xact_lock(hashtext($1))',(body.username.lower(),))
        if db.params('SELECT 1 FROM twiggy_app_v1.accounts WHERE username=$1',(body.username.lower(),)):return
        uid=int(db.params('''INSERT INTO twiggy_app_v1.users(diet,allergens,city,budget,address,latitude,longitude)
              VALUES($1,$2::jsonb,$3,$4,$5,$6,$7) RETURNING id''',(p.diet,_json(p.allergens),p.city,p.budget,p.address,p.latitude,p.longitude))[0][0])
        db.params('INSERT INTO twiggy_app_v1.accounts VALUES($1,$2,$3)',(uid,body.username.lower(),key))
        db.params('INSERT INTO twiggy_app_v1.carts(user_id) VALUES($1)',(uid,))


def login(body):
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch)
        rows=db.params('SELECT user_id,password_hash FROM twiggy_app_v1.accounts WHERE username=$1 FOR SHARE',(body.username.lower(),))
        salt,key=rows[0][1].split(':') if rows else ('00'*16,'00'*32)
        valid=compare_digest(accounts.password_key(body.password,bytes.fromhex(salt)),bytes.fromhex(key))
        if not rows or not valid:return None
        uid=int(rows[0][0]);token=secrets.token_urlsafe(32);expiry=time.time()+accounts.SESSION_SECONDS
        db.params('INSERT INTO twiggy_app_v1.tokens VALUES($1,$2,$3,FALSE)',(sha256(token.encode()).hexdigest(),uid,expiry))
    return uid,token,expiry


def revoke(raw):
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch)
        db.params('UPDATE twiggy_app_v1.tokens SET revoked=TRUE WHERE token_hash=$1',(sha256(raw.encode()).hexdigest(),))


def update_profile(uid,digest,profile):
    """Atomically update account facts and invalidate cart-bound reviews."""
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);_auth(db,uid,digest,profile_write=True)
        _,_,_,catalog=_catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        version=int(row[0][0]);conf=_conf(version+1,row[0][1])
        user={'id':uid,'diet':profile.diet,'allergens':profile.allergens,'city':profile.city,
              'budget':profile.budget,'address':profile.address,'latitude':profile.latitude,'longitude':profile.longitude}
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        needs_review=False
        try:commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected:
            needs_review=bool(items)
        db.params('''UPDATE twiggy_app_v1.users SET diet=$2,allergens=$3::jsonb,city=$4,budget=$5,address=$6,
                     latitude=$7,longitude=$8,profile_revision=profile_revision+1 WHERE id=$1''',
                  (uid,profile.diet,_json(profile.allergens),profile.city,profile.budget,profile.address,profile.latitude,profile.longitude))
        db.params('UPDATE twiggy_app_v1.carts SET version=$2 WHERE user_id=$1',(uid,version+1))
        return {'status':'OK','cart_cleared':False,'cart_needs_review':needs_review}


def customer_scope(uid,digest):
    """Non-authorizing browser marker scoped to the database and owner."""
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);_auth(db,uid,digest);generation,_,_,_=_catalog(db)
        return sha256(('twiggy-postgres-cart:'+generation+':'+str(uid)).encode()).hexdigest()


def _catalog(db):
    row=db.static('SELECT generation,revision,source,restaurants::text FROM twiggy_app_v1.catalog WHERE singleton=TRUE FOR SHARE')
    if not row:raise Rejected('Catalog unavailable.')
    generation,revision,source,raw=row[0]
    _selected_source(source)
    return generation,int(revision),source,[{**r,'catalog_source':source} for r in json.loads(raw)]


def browse_catalog():
    dsn, epoch = _settings()
    with connection(dsn) as db, transaction(db):
        _guard(db, epoch)
        return _catalog(db)[3]


def _conf(version,raw='{}'):
    """Read a closed, validated constraints schema; corrupt rows fail closed."""
    base={'budget_paise':None,'request_allergens':[],'max_eta_minutes':None,'per_item_budget_paise':None,'request_diet':None,'spice_required':False,'min_spice_level':None,'max_spice_level':None}
    try:
        stored=json.loads(raw)
        if not isinstance(stored,dict) or set(stored)-set(base):raise ValueError()
        base.update(stored)
        if (not isinstance(base['request_allergens'],list) or len(base['request_allergens'])>50 or
            any(not isinstance(x,str) or not x.strip() or len(x)>120 for x in base['request_allergens']) or
            base['request_diet'] not in (None,'veg','jain','eggetarian') or type(base['spice_required']) is not bool):raise ValueError()
        for field,maximum in (('budget_paise',1_000_000_000),('per_item_budget_paise',1_000_000_000),('max_eta_minutes',1440)):
            value=base[field]
            if value is not None and (type(value) is not int or not 0<=value<=maximum):raise ValueError()
        for field in ('min_spice_level','max_spice_level'):
            value=base[field]
            if value is not None and (type(value) is not int or not 1<=value<=5):raise ValueError()
        if base['min_spice_level'] is not None and base['max_spice_level'] is not None and base['min_spice_level']>base['max_spice_level']:raise ValueError()
    except (ValueError,TypeError,json.JSONDecodeError):raise Rejected('Order restrictions are unavailable.') from None
    return {'version':version,**base}


def context(uid,digest):
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch); user=_auth(db,uid,digest)
        _,_,source,restaurants=_catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR SHARE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        return user,_conf(int(row[0][0]),row[0][1]),restaurants,source


def restrict(uid,digest,expected,request_allergens,request_diet,max_eta_minutes,spice_required,min_spice_level,max_spice_level):
    """Apply only monotonic current-order safety restrictions for a direct client."""
    if expected is not None and (type(expected) is not int or expected<0):raise Rejected('Invalid cart revision.')
    if type(spice_required) is not bool:raise Rejected('Invalid spice restriction.')
    if (request_allergens is not None and (not isinstance(request_allergens,list) or len(request_allergens)>50 or
        any(not isinstance(x,str) or not x.strip() or len(x)>120 for x in request_allergens))):raise Rejected('Invalid exclusions.')
    if request_diet not in (None,'eggetarian','veg','jain'):raise Rejected('Invalid order diet.')
    if max_eta_minutes is not None and (type(max_eta_minutes) is not int or not 0<=max_eta_minutes<=1440):raise Rejected('Invalid ETA restriction.')
    for value in (min_spice_level,max_spice_level):
        if value is not None and (type(value) is not int or not 1<=value<=5):raise Rejected('Invalid spice restriction.')
    if all(x is None for x in (request_allergens,request_diet,max_eta_minutes,min_spice_level,max_spice_level)) and not spice_required:
        raise Rejected('Specify an order restriction.')
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);_,_,_,catalog=_catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        version=int(row[0][0])
        if expected is not None and version!=expected:raise Rejected('Cart version changed.')
        conf=_conf(version+1,row[0][1])
        if request_allergens is not None:
            conf['request_allergens']=sorted({commerce.normalize_allergen(x) for x in conf['request_allergens']+request_allergens})
            if len(conf['request_allergens'])>50:raise Rejected('Too many order exclusions.')
        if request_diet is not None:
            levels={'eggetarian':1,'veg':2,'jain':3}
            if conf['request_diet'] and levels[request_diet]<levels[conf['request_diet']]:raise Rejected('Order diet cannot be relaxed without review.')
            conf['request_diet']=request_diet
        if max_eta_minutes is not None:
            conf['max_eta_minutes']=min(max_eta_minutes,conf['max_eta_minutes']) if conf['max_eta_minutes'] is not None else max_eta_minutes
        if spice_required:conf['spice_required']=True
        if min_spice_level is not None:conf['min_spice_level']=max(conf['min_spice_level'] or 1,min_spice_level)
        if max_spice_level is not None:conf['max_spice_level']=min(conf['max_spice_level'] or 5,max_spice_level)
        # A maximum alone does not resolve an earlier qualitative request for
        # spiciness; only an explicit minimum can establish that requirement.
        if min_spice_level is not None:conf['spice_required']=False
        if conf['min_spice_level'] is not None and conf['max_spice_level'] is not None and conf['min_spice_level']>conf['max_spice_level']:
            raise Rejected('The spice range conflicts with existing requirements.')
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        try:result=commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as error:result=commerce.cart_for_review(user,conf,items,catalog,error)
        stored={key:value for key,value in conf.items() if key!='version'}
        db.params('UPDATE twiggy_app_v1.carts SET version=$2,constraints=$3::jsonb WHERE user_id=$1',(uid,version+1,_json(stored)))
        return result


def cart(uid,digest,operation_id=None):
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);_,_,_,catalog=_catalog(db)
        if operation_id is not None:
            if not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id):raise Rejected('Invalid operation identity.')
            row=db.params('SELECT result_version,recovery_epoch FROM twiggy_app_v1.cart_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
            return {'status':'COMMITTED','operation_id':operation_id,'result_cart_version':int(row[0][0])} if row and int(row[0][1])==epoch else {'status':'UNKNOWN'}
        # Lock the cart row across the item read so READ COMMITTED cannot
        # combine an old revision with newly committed item rows.
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR SHARE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        conf=_conf(int(row[0][0]),row[0][1]);items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        try:return commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as e:return commerce.cart_for_review(user,conf,items,catalog,e)


def fence_cart(uid,digest,operation_id=None):
    """Fence earlier version-bound edits and optionally tombstone one identity.

    The cart row serializes the check with every writer. A committed operation
    stays committed; an absent identity becomes permanently non-dispatchable.
    """
    if operation_id is not None and (not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id)):
        raise Rejected('Invalid operation identity.')
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);_,_,_,catalog=_catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        version=int(row[0][0]); status=None
        if operation_id is not None:
            old=db.params('SELECT recovery_epoch FROM twiggy_app_v1.cart_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
            if old:
                status='COMMITTED' if int(old[0][0])==epoch else 'UNKNOWN'
            else:
                prior=db.params('SELECT recovery_epoch FROM twiggy_app_v1.cart_operation_fences_v1 WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
                if prior and int(prior[0][0])!=epoch:status='UNKNOWN'
                else:
                    db.params('INSERT INTO twiggy_app_v1.cart_operation_fences_v1 VALUES($1,$2,$3) ON CONFLICT DO NOTHING',(uid,operation_id,epoch))
                    status='NOT_COMMITTED'
        db.params('UPDATE twiggy_app_v1.carts SET version=$2 WHERE user_id=$1',(uid,version+1))
        conf=_conf(version+1,row[0][1]);items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        try:snapshot=commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as error:snapshot=commerce.cart_for_review(user,conf,items,catalog,error)
        return {'status':status,'cart':snapshot}


def add(uid,digest,dish,quantity,operation_id,expected,*,workflow=None):
    identified=operation_id is not None
    if ((identified and (not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id) or type(expected) is not int))
        or (expected is not None and (type(expected) is not int or expected<0)) or type(quantity) is not int or not 1<=quantity<=20):
        raise Rejected('Invalid operation identity, cart version or quantity.')
    if not identified:operation_id=secrets.token_urlsafe(24)
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);generation,revision,_,catalog=_catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        version=int(row[0][0])
        if expected is None:expected=version
        workflow_id=None
        if workflow is not None:
            from backend import postgres_cart_workflow
            workflow_id=postgres_cart_workflow.validate(db,uid,digest,epoch,workflow,'add',dish,quantity,operation_id,expected)
        request_hash=sha256(_json({'dish_id':dish,'quantity':quantity,'expected_cart_version':expected}).encode()).hexdigest()
        old=db.params('SELECT request_hash,result::text,recovery_epoch FROM twiggy_app_v1.cart_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
        if old:
            if int(old[0][2])!=epoch:raise Rejected('Operation requires recovery reconciliation.')
            if old[0][0]!=request_hash:raise Rejected('Operation identity conflicts with a prior request.')
            result=json.loads(old[0][1]);result['operation']['replayed']=True
            if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
            return result
        fenced=db.params('SELECT recovery_epoch FROM twiggy_app_v1.cart_operation_fences_v1 WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
        if fenced:raise Rejected('Operation was fenced; start a new reviewed edit.')
        if version!=expected:raise Rejected('Cart version changed.')
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        items[dish]=items.get(dish,0)+quantity
        result=commerce.snapshot(user,_conf(version+1,row[0][1]),items,catalog,require_items=False)
        db.params('INSERT INTO twiggy_app_v1.cart_items(user_id,dish_id,quantity) VALUES($1,$2,$3) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=EXCLUDED.quantity',(uid,dish,items[dish]))
        db.params('UPDATE twiggy_app_v1.carts SET version=$2 WHERE user_id=$1',(uid,version+1))
        result['operation']={'id':operation_id,'status':'COMMITTED','result_cart_version':version+1,'replayed':False}
        db.params('INSERT INTO twiggy_app_v1.cart_operations VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb)',(uid,operation_id,request_hash,epoch,generation,revision,version+1,_json(result)))
        if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
        return result


def edit(uid,digest,dish,quantity,operation,operation_id,expected,*,workflow=None):
    """Direct-client identified set/remove; no workflow authority is implied."""
    if operation not in ('set','remove') or not isinstance(dish,str) or not 1<=len(dish)<=120:
        raise Rejected('Invalid cart edit.')
    identified=operation_id is not None
    if ((identified and (not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id) or type(expected) is not int))
        or (expected is not None and (type(expected) is not int or expected<0))
        or type(quantity) is not int or (operation=='set' and not 0<=quantity<=20)):
        raise Rejected('Invalid operation identity, cart version or quantity.')
    if not identified:operation_id=secrets.token_urlsafe(24)
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);generation,revision,_,catalog=_catalog(db)
        cart_row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not cart_row:raise Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        version=int(cart_row[0][0]);expected=version if expected is None else expected
        workflow_id=None
        if workflow is not None:
            from backend import postgres_cart_workflow
            workflow_id=postgres_cart_workflow.validate(db,uid,digest,epoch,workflow,operation,dish,quantity,operation_id,expected)
        request_hash=sha256(_json({'operation':operation,'dish_id':dish,'quantity':quantity,'expected_cart_version':expected}).encode()).hexdigest()
        old=db.params('SELECT request_hash,result::text,recovery_epoch FROM twiggy_app_v1.cart_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
        if old:
            if int(old[0][2])!=epoch:raise Rejected('Operation requires recovery reconciliation.')
            if old[0][0]!=request_hash:raise Rejected('Operation identity conflicts with a prior request.')
            result=json.loads(old[0][1]);result['operation']['replayed']=True
            if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
            return result
        fenced=db.params('SELECT recovery_epoch FROM twiggy_app_v1.cart_operation_fences_v1 WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
        if fenced:raise Rejected('Operation was fenced; start a new reviewed edit.')
        if version!=expected:raise Rejected('Cart version changed.')
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        if dish not in items:raise Rejected('Dish is not in the cart.')
        original=items[dish]
        if operation=='remove' or quantity==0:items.pop(dish)
        else:items[dish]=quantity
        conf=_conf(version+1,cart_row[0][1])
        try:result=commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as error:
            if items.get(dish,0)>=original:raise
            result=commerce.cart_for_review(user,conf,items,catalog,error)
        if dish not in items:db.params('DELETE FROM twiggy_app_v1.cart_items WHERE user_id=$1 AND dish_id=$2',(uid,dish))
        else:db.params('UPDATE twiggy_app_v1.cart_items SET quantity=$3 WHERE user_id=$1 AND dish_id=$2',(uid,dish,quantity))
        db.params('UPDATE twiggy_app_v1.carts SET version=$2 WHERE user_id=$1',(uid,version+1))
        result['operation']={'id':operation_id,'status':'COMMITTED','result_cart_version':version+1,'replayed':False}
        db.params('INSERT INTO twiggy_app_v1.cart_operations VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb)',(uid,operation_id,request_hash,epoch,generation,revision,version+1,_json(result)))
        if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
        return result


def preview(uid,digest,*,workflow=None):
    """Issue a review-bound token; preview itself is not approval."""
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);generation,revision,_,catalog=_catalog(db)
        row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        from backend.postgres_genie_checkout import require_clear
        require_clear(db,uid,epoch)
        workflow_id=None
        if workflow is not None:
            from backend import postgres_cart_workflow
            workflow_id=postgres_cart_workflow.validate_effect(db,uid,digest,epoch,workflow,'preview',{})
        version=int(row[0][0]);items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        snapshot=commerce.snapshot(user,_conf(version,row[0][1]),items,catalog)
        token=secrets.token_urlsafe(32);now=time.time();expiry=now+commerce.PREVIEW_TTL_SECONDS
        db.params('INSERT INTO twiggy_app_v1.confirmations VALUES($1,$2,$3::jsonb,$4,FALSE,$5,$6,$7,$8)',
                  (sha256(token.encode()).hexdigest(),uid,_json(snapshot),expiry,version,generation,revision,epoch))
        if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
        return {'confirmation_id':token,'expires_at':commerce.timestamp(expiry),'preview':snapshot,
                'high_value_acknowledgement_required':snapshot['total_paise']>commerce.HIGH_VALUE_PAISE,
                'warnings':['Synthetic simulated order; preview does not establish approval.']}


def place(uid,digest,confirmation,acknowledgement,*,workflow=None):
    """An explicit direct customer call consumes a bound single-use preview."""
    if not isinstance(confirmation,str) or not 1<=len(confirmation)<=200:raise Rejected('Invalid confirmation.')
    token_hash=sha256(confirmation.encode()).hexdigest();dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);generation,revision,_,catalog=_catalog(db)
        cart_row=db.params('SELECT version,constraints::text FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not cart_row:raise Rejected('Cart unavailable.')
        workflow_id=None
        if workflow is not None:
            from backend import postgres_cart_workflow
            workflow_id=postgres_cart_workflow.validate_effect(db,uid,digest,epoch,workflow,'placement',{'confirmation_id':confirmation,'acknowledgement':acknowledgement})
        marker=db.params('SELECT confirmation_hash,recovery_epoch,state FROM twiggy_app_v1.genie_checkout_v1 WHERE user_id=$1',(uid,))
        if marker and (int(marker[0][1])!=epoch or (marker[0][2]=='DISPATCHED' and marker[0][0]!=token_hash)):
            raise Rejected('An earlier order requires reconciliation.')
        row=db.params('SELECT snapshot::text,expires_at,consumed,cart_version,catalog_generation,catalog_revision,recovery_epoch FROM twiggy_app_v1.confirmations WHERE token_hash=$1 AND user_id=$2 FOR UPDATE',(token_hash,uid))
        if not row or not cart_row:raise Rejected('Confirmation is invalid.')
        saved,expiry,consumed,version,saved_generation,saved_revision,saved_epoch=row[0]
        if int(saved_epoch)!=epoch:raise Rejected('Confirmation requires recovery reconciliation.')
        if consumed=='t':
            orders=db.params('SELECT id FROM twiggy_app_v1.orders WHERE confirmation_hash=$1 AND user_id=$2',(token_hash,uid))
            if not orders:raise Rejected('Order outcome requires reconciliation.')
            if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
            return {'order_id':orders[0][0],'retry':True}
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        if now>=float(expiry) or int(cart_row[0][0])!=int(version) or (generation,revision)!=(saved_generation,int(saved_revision)):
            raise Rejected('Preview is stale or expired; review again.')
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        live=commerce.snapshot(user,_conf(int(version),cart_row[0][1]),items,catalog)
        if live!=json.loads(saved):raise Rejected('Preview is stale; review again.')
        if live['total_paise']>commerce.HIGH_VALUE_PAISE and (type(acknowledgement) is not int or acknowledgement!=live['total_paise']):
            raise Rejected('High-value order requires acknowledgement of the exact total in paise.')
        order=secrets.token_urlsafe(18)
        db.params('INSERT INTO twiggy_app_v1.orders VALUES($1,$2,$3,$4::jsonb,$5,NULL,$6)',(order,uid,token_hash,_json(live),now,epoch))
        db.params('INSERT INTO twiggy_app_v1.order_events(event_id,order_id,sequence,kind,created_at) VALUES($1,$2,1,\'PLACED\',$3)',(secrets.token_hex(16),order,now))
        db.params('UPDATE twiggy_app_v1.confirmations SET consumed=TRUE WHERE token_hash=$1 AND user_id=$2',(token_hash,uid))
        db.params('DELETE FROM twiggy_app_v1.cart_items WHERE user_id=$1',(uid,))
        db.params("UPDATE twiggy_app_v1.carts SET version=version+1,constraints='{}'::jsonb WHERE user_id=$1",(uid,))
        if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
        return {'order_id':order,'retry':False,'state':'PLACED','snapshot':live,'simulated':True}


def track(uid,digest,order_id=None,confirmation=None):
    dsn,epoch=_settings()
    if bool(order_id)==bool(confirmation):raise Rejected('Provide one order ID or confirmation ID.')
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);_auth(db,uid,digest)
        if confirmation:
            key=sha256(confirmation.encode()).hexdigest()
            row=db.params('SELECT id,snapshot::text,placed_at,cancelled_at FROM twiggy_app_v1.orders WHERE user_id=$1 AND confirmation_hash=$2',(uid,key))
        else:row=db.params('SELECT id,snapshot::text,placed_at,cancelled_at FROM twiggy_app_v1.orders WHERE user_id=$1 AND id=$2',(uid,order_id))
        if not row:
            if confirmation:return None
            raise Rejected('Order not found.')
        r=row[0]
        return commerce.order_status((r[0],r[1],float(r[2]),float(r[3]) if r[3] is not None else None),time.time())


def cancel(uid,digest,order_id,operation_id=None,*,workflow=None):
    if not isinstance(order_id,str) or not 1<=len(order_id)<=120:raise Rejected('Invalid order.')
    if operation_id is not None and (not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id)):
        raise Rejected('Invalid cancellation operation identity.')
    request_hash=sha256(_json({'order_id':order_id}).encode()).hexdigest();dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);_auth(db,uid,digest)
        row=db.params('SELECT id,snapshot::text,placed_at,cancelled_at,recovery_epoch FROM twiggy_app_v1.orders WHERE id=$1 AND user_id=$2 FOR UPDATE',(order_id,uid))
        if not row:raise Rejected('Order not found.')
        workflow_id=None
        if workflow is not None:
            from backend import postgres_cart_workflow
            workflow_id=postgres_cart_workflow.validate_effect(db,uid,digest,epoch,workflow,'cancellation',{'order_id':order_id,'operation_id':operation_id})
        r=row[0]
        if int(r[4])!=epoch:raise Rejected('Order requires recovery reconciliation.')
        if operation_id:
            old=db.params('SELECT request_hash,cancelled_at,recovery_epoch FROM twiggy_app_v1.cancellation_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
            if old:
                if int(old[0][2])!=epoch or old[0][0]!=request_hash or r[3] is None or float(r[3])!=float(old[0][1]):raise Rejected('Cancellation requires reconciliation.')
                if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
                return {**commerce.order_status((r[0],r[1],float(r[2]),float(r[3])),time.time()),'operation':{'id':operation_id,'status':'COMMITTED','replayed':True}}
        now=float(db.static('SELECT EXTRACT(EPOCH FROM clock_timestamp())')[0][0])
        current=commerce.order_status((r[0],r[1],float(r[2]),float(r[3]) if r[3] is not None else None),now)
        if current['state']!='PLACED':raise Rejected('Cancellation is available only while the simulated order is PLACED.')
        db.params('UPDATE twiggy_app_v1.orders SET cancelled_at=$3 WHERE id=$1 AND user_id=$2',(order_id,uid,now))
        db.params('INSERT INTO twiggy_app_v1.order_events(event_id,order_id,sequence,kind,created_at) VALUES($1,$2,2,\'CANCELLED\',$3)',(secrets.token_hex(16),order_id,now))
        if operation_id:
            db.params('INSERT INTO twiggy_app_v1.cancellation_operations VALUES($1,$2,$3,$4,$5,$6)',(uid,operation_id,request_hash,order_id,now,epoch))
        result=commerce.order_status((r[0],r[1],float(r[2]),now),now)
        if operation_id:result['operation']={'id':operation_id,'status':'COMMITTED','replayed':False}
        if workflow_id is not None:postgres_cart_workflow.complete(db,workflow_id)
        return result
