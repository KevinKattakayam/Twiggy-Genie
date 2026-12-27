"""Opt-in reconstruction of a committed individual SQLite order placement.

Only a placement whose customer, catalog, cart and confirmation match the
bound backup is reconstructable. Other placements record a coverage gap; they
are not blocked. Export is explicit. Recovery never replays a checkout, never
reopens admission and cannot establish an unobserved tail.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re

from backend import cart_reconstruction_evidence as cart_evidence
from backend import evidence_auth_v14 as auth, order_evidence_export as dest, restore_lab
from backend.dev_api import connect


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def _hash(value):
    return sha256(_canonical(value).encode()).hexdigest()


def _id(uid,confirmation):
    return sha256(('placement-reconstruction-v1:'+str(uid)+':'+confirmation).encode()).hexdigest()[:32]


def enable(path,backup_path,reference,key_directory):
    backup=Path(backup_path)
    if not backup.is_absolute() or backup.is_symlink() or not backup.is_file():raise dest.EvidenceError('Backup unavailable.')
    digest=restore_lab._hash(backup)
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);policy=record.get('cart_evidence_auth_v1');auth._validate_policy(policy)
        if record['state']!='READY':raise dest.EvidenceError('Recovery authority unavailable.')
        fd,_=auth._directory(key_directory,(policy['key_directory_device'],policy['key_directory_inode']));os.close(fd)
        with closing(connect(path,mode='rw')) as db,db:
            db.execute('BEGIN IMMEDIATE');binding=getattr(db,'recovery_binding',None);destination=dest._policy(db)
            if (not isinstance(binding,dict) or not destination or destination[5]!=_canonical(binding) or
                (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch'))):
                raise dest.EvidenceError('Recovery authority differs.')
            auth._isolate(key_directory,destination[1],key_expected=(policy['key_directory_device'],policy['key_directory_inode']),evidence_expected=(destination[3],destination[4]))
            with closing(restore_lab._connect(backup)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Backup identity differs.')
            wanted=(str(backup),digest,_canonical(binding))
            row=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM placement_reconstruction_policy_v1 WHERE id=1').fetchone()
            if row:
                if tuple(row)!=wanted:raise dest.EvidenceError('Placement evidence policy already configured.')
                return {'status':'ALREADY_ENABLED'}
            db.execute('INSERT INTO placement_reconstruction_policy_v1 VALUES(1,?,?,?)',wanted)
    return {'status':'ENABLED'}


def _rows(db,uid,confirmation):
    """Exact state consumed by the placement, excluding credentials."""
    result={}
    for table in ('cart_settings','cart_items','cart_item_limits','cart_order_diet','cart_unverified_spice','cart_spice_levels','meal_allocations','meal_allocation_fingerprints'):
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
        result[table]=db.execute('SELECT * FROM '+table+' WHERE user_id=? ORDER BY rowid',(uid,)).fetchall() if exists else None
    for table in ('confirmations','confirmation_catalog_revisions','confirmation_recovery_bindings'):
        result[table]=db.execute('SELECT * FROM '+table+' WHERE token_hash=?',(confirmation,)).fetchall()
    return result


def capture_before(db,uid,confirmation):
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM placement_reconstruction_policy_v1 WHERE id=1').fetchone()
    if not policy:return None
    binding=getattr(db,'recovery_binding',None)
    if not db.in_transaction or _canonical(binding)!=policy[2] or restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Placement backup authority changed.')
    with closing(restore_lab._connect(policy[0])) as saved:
        if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Placement backup identity differs.')
        same=_rows(db,uid,confirmation)==_rows(saved,uid,confirmation)
    try:cart_evidence._check_backup_scope(db,policy[0],policy[1],uid,binding)
    except dest.EvidenceError:same=False
    if restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Placement backup changed.')
    return {'binding':binding,'backup_path':policy[0],'backup_sha256':policy[1],'covered':same}


def capture_committed(db,uid,confirmation,order_id,placed_at,before):
    if before is None:return
    if not db.in_transaction:raise dest.EvidenceError('Placement capture requires a transaction.')
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM placement_reconstruction_policy_v1 WHERE id=1').fetchone()
    if (not policy or tuple(policy)!=(before['backup_path'],before['backup_sha256'],_canonical(before['binding']))
        or restore_lab._hash(before['backup_path'])!=before['backup_sha256']):raise dest.EvidenceError('Placement backup authority changed.')
    event=db.execute("SELECT event_id,created_at FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=1 AND kind='PLACED'",(order_id,uid)).fetchone()
    if not event or event[1]!=placed_at:raise dest.EvidenceError('Placement event unavailable.')
    body={'schema_version':1,'user_id':uid,'confirmation_hash':confirmation,'before':{'binding':before['binding'],'backup_sha256':before['backup_sha256']}}
    if before['covered']:body.update(order_id=order_id,placed_at=placed_at,event_id=event[0])
    else:body['coverage']='PRECONDITIONS_NOT_IN_BACKUP'
    _validate(body)
    cursor=db.execute('INSERT INTO placement_reconstruction_evidence_v1(user_id,confirmation_hash,payload,payload_sha256) VALUES(?,?,?,?)',
               (uid,confirmation,_canonical(body),_hash(body)))
    from backend import ordered_reconstruction
    ordered_reconstruction.capture(db,'placement',cursor.lastrowid,_id(uid,confirmation),_hash(body),body['before'],bool(body.get('coverage')))


def _validate(body):
    try:
        common={'schema_version','user_id','confirmation_hash','before'};gap=body.get('coverage')=='PRECONDITIONS_NOT_IN_BACKUP'
        if set(body)!=(common|({'coverage'} if gap else {'order_id','placed_at','event_id'})):raise ValueError()
        b=body['before']
        if (type(body['schema_version']) is not int or body['schema_version']!=1 or type(body['user_id']) is not int or body['user_id']<1 or
            not re.fullmatch('[0-9a-f]{64}',body['confirmation_hash']) or set(b)!={'binding','backup_sha256'} or
            not isinstance(b['binding'],dict) or not re.fullmatch('[0-9a-f]{64}',b['backup_sha256'])):raise ValueError()
        if not gap and (not isinstance(body['order_id'],str) or not 1<=len(body['order_id'])<=120 or
            type(body['placed_at']) not in (int,float) or not math.isfinite(body['placed_at']) or
            not re.fullmatch('[0-9a-f]{32}',body['event_id'])):raise ValueError()
    except (TypeError,KeyError,ValueError):raise dest.EvidenceError('Placement evidence invalid.') from None


def export(path,uid,confirmation,reference,key_directory):
    if type(uid) is not int or uid<1 or not isinstance(confirmation,str) or not re.fullmatch('[0-9a-f]{64}',confirmation):raise dest.EvidenceError('Placement identity invalid.')
    with closing(connect(path,mode='ro')) as db:
        row=db.execute('SELECT sequence,payload,payload_sha256 FROM placement_reconstruction_evidence_v1 WHERE user_id=? AND confirmation_hash=?',(uid,confirmation)).fetchone();policy=dest._policy(db)
        if not row or not policy:raise dest.EvidenceError('Placement evidence unavailable.')
        sequence,raw,digest=row;body=json.loads(raw);_validate(body)
        if (_hash(body)!=digest or body['user_id']!=uid or body['confirmation_hash']!=confirmation or
            _canonical(body['before']['binding'])!=policy[5] or _canonical(getattr(db,'recovery_binding',None))!=policy[5]):raise dest.EvidenceError('Placement evidence changed.')
    identifier=_id(uid,confirmation);payload=dest._json({'body':body,'sha256':digest,'authenticity':'UNSIGNED'})+b'\n'
    with auth.publication_guard(reference,policy):dest._write(policy,identifier,payload)
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding'];a=record.get('cart_evidence_auth_v1');auth._validate_policy(a)
        if (record['state']!='READY' or (record['deployment'],record['database'],record['epoch'])!=(binding['deployment'],binding['database'],binding['epoch']) or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')!=key_directory):raise dest.EvidenceError('Placement signing authority unavailable.')
        stream=record.setdefault('placement_reconstruction_v1',{}).setdefault(policy[0],{'destination_device':policy[3],'destination_inode':policy[4],'entries':{}})
        if (stream['destination_device'],stream['destination_inode'])!=(policy[3],policy[4]):raise dest.EvidenceError('Placement destination changed.')
        entries=stream['entries'];entry={'evidence_id':identifier,'sha256':digest}
        if body.get('coverage'):entry['coverage']='GAP'
        if len(entries)>=1000 and str(sequence) not in entries:raise dest.EvidenceError('Placement evidence capacity exhausted.')
        if str(sequence) in entries and entries[str(sequence)]!=entry:raise dest.EvidenceError('Placement evidence conflicts.')
        auth.sign_locked(record,a,policy,body,sequence,identifier,digest,purpose='twiggy.placement-reconstruction')
        entries[str(sequence)]=entry;restore_lab._write(ref,record)
    return {'status':'GAP_RECORDED' if body.get('coverage') else 'EXPORTED','evidence_id':identifier,'sequence':sequence,'tail':'UNKNOWN'}


def _backup_confirmation(saved,body):
    row=saved.execute('SELECT snapshot,expires_at,consumed FROM confirmations WHERE token_hash=? AND user_id=?',
                      (body['confirmation_hash'],body['user_id'])).fetchone()
    if not row or row[2]!=0 or body['placed_at']>=row[1]:raise ValueError('Backup confirmation unavailable.')
    return row[0]


def _verify_restored(db,saved,body):
    uid=body['user_id'];digest=body['confirmation_hash'];snapshot=_backup_confirmation(saved,body)
    if db.execute('SELECT user_id,confirmation_hash,snapshot,placed_at,cancelled_at FROM orders WHERE id=?',(body['order_id'],)).fetchone()!=(uid,digest,snapshot,body['placed_at'],None):return False
    if db.execute('SELECT consumed FROM confirmations WHERE token_hash=? AND user_id=?',(digest,uid)).fetchone()!=(1,):return False
    event=db.execute("SELECT event_id,state,last_error FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=1 AND kind='PLACED'",(body['order_id'],uid)).fetchone()
    if event!=(body['event_id'],'DEAD','RECOVERY_DELIVERY_UNKNOWN'):return False
    columns=[r[1] for r in saved.execute('PRAGMA table_info(cart_settings)')]
    original=saved.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    current=db.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    if not original or not current:return False
    expected=dict(zip(columns,original));expected.update(version=expected['version']+1,budget_paise=None,request_allergens='[]',max_eta_minutes=None)
    if tuple(expected[c] for c in columns)!=current:return False
    for table in ('cart_items','cart_item_limits','cart_order_diet','cart_unverified_spice','cart_spice_levels','meal_allocations','meal_allocation_fingerprints'):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() and db.execute('SELECT 1 FROM '+table+' WHERE user_id=? LIMIT 1',(uid,)).fetchone():return False
    return True


def reconstruct_fenced(database,reference,evidence_path,backup_path,key_directory,*,verify_only=False):
    """Restore a signed placement fact into an already-fenced database."""
    evidence=Path(evidence_path)
    if not evidence.is_absolute() or evidence.is_symlink():raise restore_lab.RecoveryBlocked('Placement evidence path invalid.')
    try:
        fd,_=dest._directory(str(evidence.parent))
        try:envelope=json.loads(dest._read(fd,evidence.name))
        finally:os.close(fd)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED':raise ValueError()
        body=envelope['body'];_validate(body);digest=envelope['sha256'];uid=body['user_id'];confirmation=body['confirmation_hash']
        identifier=_id(uid,confirmation)
        if body.get('coverage') or _hash(body)!=digest or evidence.name!=identifier+'.json':raise ValueError()
    except (OSError,TypeError,ValueError,KeyError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Placement evidence invalid or outside coverage.') from None
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding']
        if (record['state']!='RECONCILIATION_REQUIRED' or record.get('backup_sha256')!=body['before']['backup_sha256'] or
            (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1)):
            raise restore_lab.RecoveryBlocked('Placement recovery authority differs.')
        matches=[(name,stream,seq) for name,stream in record.get('placement_reconstruction_v1',{}).items()
                 for seq,entry in stream.get('entries',{}).items() if entry=={'evidence_id':identifier,'sha256':digest}]
        if len(matches)!=1:raise restore_lab.RecoveryBlocked('Placement evidence anchor unavailable.')
        stream_id,stream,raw_sequence=matches[0]
        try:
            sequence=int(raw_sequence)
            if str(sequence)!=raw_sequence or not 1<=sequence<=1000 or any(str(i) not in stream['entries'] or stream['entries'][str(i)].get('coverage') for i in range(1,sequence+1)):raise ValueError()
            policy=(stream_id,str(evidence.parent),None,stream['destination_device'],stream['destination_inode'],_canonical(binding))
            auth.verify_locked(record,policy,identifier,digest,sequence,body,key_directory,required=True,purpose='twiggy.placement-reconstruction')
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
            with closing(restore_lab._connect(backup_path)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError()
                snapshot=_backup_confirmation(saved,body)
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
        except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Placement authentication or backup invalid.') from None
        with closing(restore_lab._connect(database)) as db,db,closing(restore_lab._connect(backup_path)) as saved:
            db.execute('PRAGMA foreign_keys=ON');db.execute('BEGIN IMMEDIATE')
            if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']) or db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise restore_lab.RecoveryBlocked('Restored database invalid.')
            for i in range(1,sequence):
                try:
                    entry=stream['entries'][str(i)];prior=db.execute('SELECT payload,payload_sha256 FROM placement_reconstruction_evidence_v1 WHERE sequence=?',(i,)).fetchone()
                    if not prior or prior[1]!=entry['sha256']:raise ValueError()
                    previous=json.loads(prior[0]);_validate(previous)
                    if (previous.get('coverage') or _hash(previous)!=prior[1] or _id(previous['user_id'],previous['confirmation_hash'])!=entry['evidence_id'] or
                        previous['before']['binding']!=binding or previous['before']['backup_sha256']!=record['backup_sha256']):raise ValueError()
                    auth.verify_locked(record,policy,entry['evidence_id'],prior[1],i,previous,key_directory,required=True,purpose='twiggy.placement-reconstruction')
                    if not _verify_restored(db,saved,previous):raise ValueError()
                except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Earlier placement evidence is missing or inconsistent.') from None
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise restore_lab.RecoveryBlocked('Placement backup changed during verification.')
            prior=db.execute('SELECT payload_sha256 FROM placement_reconstruction_evidence_v1 WHERE sequence=?',(sequence,)).fetchone()
            if prior:
                if prior[0]!=digest or not _verify_restored(db,saved,body):raise restore_lab.RecoveryBlocked('Reconstructed placement differs.')
                return {'status':'ALREADY_RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN'}
            if verify_only:
                raise restore_lab.RecoveryBlocked('Earlier ordered operation has not been reconstructed.')
            try:
                cart_evidence._check_backup_scope(db,backup_path,record['backup_sha256'],uid,binding)
                expected=_rows(saved,uid,confirmation)
                # Restore admission intentionally consumes every old approval.
                # Verify that fencing instead of restoring expired authority.
                expected['confirmations']=[(*row[:4],1) for row in expected['confirmations']]
                if _rows(db,uid,confirmation)!=expected:raise ValueError()
                if db.execute('SELECT 1 FROM orders WHERE id=? OR confirmation_hash=?',(body['order_id'],confirmation)).fetchone():raise ValueError()
            except (dest.EvidenceError,ValueError):raise restore_lab.RecoveryBlocked('Placement precondition differs.') from None
            db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)',(body['order_id'],uid,confirmation,snapshot,body['placed_at']))
            if db.execute('SELECT consumed FROM confirmations WHERE token_hash=? AND user_id=?',(confirmation,uid)).fetchone()!=(1,):raise restore_lab.RecoveryBlocked('Confirmation is not fenced.')
            db.execute('DELETE FROM cart_items WHERE user_id=?',(uid,))
            db.execute("UPDATE cart_settings SET version=version+1,budget_paise=NULL,request_allergens='[]',max_eta_minutes=NULL WHERE user_id=?",(uid,))
            for table in ('cart_item_limits','cart_order_diet','cart_unverified_spice','cart_spice_levels','meal_allocations','meal_allocation_fingerprints'):
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():db.execute('DELETE FROM '+table+' WHERE user_id=?',(uid,))
            if db.execute("UPDATE order_lifecycle_outbox_v1 SET event_id=?,state='DEAD',last_error='RECOVERY_DELIVERY_UNKNOWN' WHERE order_id=? AND user_id=? AND sequence=1 AND kind='PLACED' AND state='PENDING'",(body['event_id'],body['order_id'],uid)).rowcount!=1:raise restore_lab.RecoveryBlocked('Placement event cannot be fenced.')
            db.execute('INSERT INTO placement_reconstruction_evidence_v1(sequence,user_id,confirmation_hash,payload,payload_sha256) VALUES(?,?,?,?,?)',(sequence,uid,confirmation,_canonical(body),digest))
            if not _verify_restored(db,saved,body):raise restore_lab.RecoveryBlocked('Placement reconstruction failed verification.')
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise restore_lab.RecoveryBlocked('Placement backup changed during reconstruction.')
        with closing(restore_lab._connect(database)) as checked,closing(restore_lab._connect(backup_path)) as saved:
            if (restore_lab._hash(backup_path)!=record['backup_sha256'] or checked.execute('PRAGMA integrity_check').fetchone()!=('ok',)
                or not _verify_restored(checked,saved,body)):raise restore_lab.RecoveryBlocked('Committed placement verification failed.')
        return {'status':'RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN'}


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Manage backup-bound signed placement reconstruction; never reopens admission.')
    parser.add_argument('action',choices=('enable','export','reconstruct'))
    parser.add_argument('--database',required=True);parser.add_argument('--reference',required=True);parser.add_argument('--key-directory',required=True)
    parser.add_argument('--backup');parser.add_argument('--evidence');parser.add_argument('--user',type=int);parser.add_argument('--confirmation-hash')
    args=parser.parse_args()
    if args.action=='enable':
        if not args.backup:parser.error('enable requires --backup')
        result=enable(args.database,args.backup,args.reference,args.key_directory)
    elif args.action=='export':
        if args.user is None or not args.confirmation_hash:parser.error('export requires --user and --confirmation-hash')
        result=export(args.database,args.user,args.confirmation_hash,args.reference,args.key_directory)
    else:
        if not args.backup or not args.evidence:parser.error('reconstruct requires --backup and --evidence')
        result=reconstruct_fenced(args.database,args.reference,args.evidence,args.backup,args.key_directory)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
