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


def setup(restaurants, source):
    if source!='synthetic-development-only':raise StorageUnavailable('PostgreSQL catalog import is not supported for this source')
    dsn,epoch=_settings()
    ddl=Path(__file__).with_name('postgres_migrations').joinpath('001_application_slice.sql').read_text()
    with connection(dsn) as db,transaction(db):
        db.static('SELECT pg_advisory_xact_lock(71423,1)')
        db.static(ddl)
        db.params("INSERT INTO twiggy_app_v1.recovery(singleton,epoch,state) VALUES(TRUE,$1,'READY') ON CONFLICT DO NOTHING",(epoch,))
        _guard(db,epoch)
        db.params("INSERT INTO twiggy_app_v1.catalog(singleton,generation,revision,source,restaurants) VALUES(TRUE,$1,1,$2,$3::jsonb) ON CONFLICT DO NOTHING",(secrets.token_hex(16),source,_json(restaurants)))
        row=db.static('SELECT source FROM twiggy_app_v1.catalog WHERE singleton=TRUE')
        if not row or row[0][0]!=source:raise StorageUnavailable('PostgreSQL catalog source mismatch')


def _profile(row):
    return {'id':int(row[0]),'diet':row[1],'allergens':json.loads(row[2]),'city':row[3],
            'budget':int(row[4]),'address':row[5],'latitude':float(row[6]) if row[6] is not None else None,
            'longitude':float(row[7]) if row[7] is not None else None}


def _auth(db,uid,digest):
    rows=db.params('''SELECT u.id,u.diet,u.allergens::text,u.city,u.budget,u.address,u.latitude,u.longitude,t.expires_at
       FROM twiggy_app_v1.tokens t JOIN twiggy_app_v1.users u ON u.id=t.user_id
       WHERE t.token_hash=$1 AND t.user_id=$2 AND NOT t.revoked
       FOR SHARE OF t,u''',(digest,uid))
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


def _catalog(db):
    row=db.static('SELECT generation,revision,source,restaurants::text FROM twiggy_app_v1.catalog WHERE singleton=TRUE FOR SHARE')
    if not row:raise Rejected('Catalog unavailable.')
    generation,revision,source,raw=row[0]
    return generation,int(revision),source,[{**r,'catalog_source':source} for r in json.loads(raw)]


def _conf(version):
    return {'version':version,'budget_paise':None,'request_allergens':[],'max_eta_minutes':None,'per_item_budget_paise':None,'request_diet':None,'spice_required':False,'min_spice_level':None,'max_spice_level':None}


def context(uid,digest):
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch); user=_auth(db,uid,digest)
        _,_,source,restaurants=_catalog(db)
        return user,_conf(0),restaurants,source


def cart(uid,digest,operation_id=None):
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);_,_,_,catalog=_catalog(db)
        if operation_id is not None:
            if not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id):raise Rejected('Invalid operation identity.')
            row=db.params('SELECT result_version,recovery_epoch FROM twiggy_app_v1.cart_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
            return {'status':'COMMITTED','operation_id':operation_id,'result_cart_version':int(row[0][0])} if row and int(row[0][1])==epoch else {'status':'UNKNOWN'}
        row=db.params('SELECT version FROM twiggy_app_v1.carts WHERE user_id=$1',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        conf=_conf(int(row[0][0]));items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        try:return commerce.snapshot(user,conf,items,catalog,require_items=False)
        except commerce.Rejected as e:return commerce.cart_for_review(user,conf,items,catalog,e)


def add(uid,digest,dish,quantity,operation_id,expected):
    identified=operation_id is not None
    if ((identified and (not isinstance(operation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',operation_id) or type(expected) is not int))
        or (expected is not None and (type(expected) is not int or expected<0)) or type(quantity) is not int or not 1<=quantity<=20):
        raise Rejected('Invalid operation identity, cart version or quantity.')
    if not identified:operation_id=secrets.token_urlsafe(24)
    dsn,epoch=_settings()
    with connection(dsn) as db,transaction(db):
        _guard(db,epoch);user=_auth(db,uid,digest);generation,revision,_,catalog=_catalog(db)
        row=db.params('SELECT version FROM twiggy_app_v1.carts WHERE user_id=$1 FOR UPDATE',(uid,))
        if not row:raise Rejected('Cart unavailable.')
        version=int(row[0][0])
        if expected is None:expected=version
        request_hash=sha256(_json({'dish_id':dish,'quantity':quantity,'expected_cart_version':expected}).encode()).hexdigest()
        old=db.params('SELECT request_hash,result::text,recovery_epoch FROM twiggy_app_v1.cart_operations WHERE user_id=$1 AND operation_id=$2',(uid,operation_id))
        if old:
            if int(old[0][2])!=epoch:raise Rejected('Operation requires recovery reconciliation.')
            if old[0][0]!=request_hash:raise Rejected('Operation identity conflicts with a prior request.')
            result=json.loads(old[0][1]);result['operation']['replayed']=True;return result
        if version!=expected:raise Rejected('Cart version changed.')
        items={r[0]:int(r[1]) for r in db.params('SELECT dish_id,quantity FROM twiggy_app_v1.cart_items WHERE user_id=$1 ORDER BY dish_id',(uid,))}
        items[dish]=items.get(dish,0)+quantity
        result=commerce.snapshot(user,_conf(version+1),items,catalog,require_items=False)
        db.params('INSERT INTO twiggy_app_v1.cart_items(user_id,dish_id,quantity) VALUES($1,$2,$3) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=EXCLUDED.quantity',(uid,dish,items[dish]))
        db.params('UPDATE twiggy_app_v1.carts SET version=$2 WHERE user_id=$1',(uid,version+1))
        result['operation']={'id':operation_id,'status':'COMMITTED','result_cart_version':version+1,'replayed':False}
        db.params('INSERT INTO twiggy_app_v1.cart_operations VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb)',(uid,operation_id,request_hash,epoch,generation,revision,version+1,_json(result)))
        return result
