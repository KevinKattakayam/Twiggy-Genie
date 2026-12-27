"""Backup-bound signed reconstruction of eligible committed group checkouts.

The enrolled backup must contain the exact independently verified checkout
review. This reconstructs facts, never replays approval, and leaves admission and
both delivery streams fenced. Cross-stream ordering and the tail are unknown.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from backend import evidence_auth_v14 as auth, order_evidence_export as dest, restore_lab
from backend.dev_api import connect


def _canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def _hash(value):return sha256(_canonical(value).encode()).hexdigest()
def _id(group,checkout):return sha256(('group-checkout-reconstruction-v1:'+group+':'+checkout).encode()).hexdigest()[:32]


class _HistoricalConnection(sqlite3.Connection):
    pass


def _historical(path,binding,*,write=False):
    """Read historical facts with the signed original binding, not fresh authority."""
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():raise restore_lab.RecoveryBlocked('Invalid database.')
    db=sqlite3.connect(path.resolve().as_uri()+('?mode=rw' if write else '?mode=ro'),uri=True,timeout=10,factory=_HistoricalConnection)
    db.recovery_binding=binding
    return db


def enable(path,backup_path,reference,key_directory):
    backup=Path(backup_path)
    if not backup.is_absolute() or backup.is_symlink() or not backup.is_file():raise dest.EvidenceError('Backup unavailable.')
    checksum=restore_lab._hash(backup)
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);keys=record.get('cart_evidence_auth_v1');auth._validate_policy(keys)
        if record['state']!='READY':raise dest.EvidenceError('Recovery authority unavailable.')
        fd,_=auth._directory(key_directory,(keys['key_directory_device'],keys['key_directory_inode']));os.close(fd)
        with closing(connect(path,mode='rw')) as db,db:
            db.execute('BEGIN IMMEDIATE');binding=getattr(db,'recovery_binding',None);destination=dest._policy(db)
            if (not isinstance(binding,dict) or not destination or destination[5]!=_canonical(binding) or
                (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch'))):
                raise dest.EvidenceError('Recovery authority differs.')
            auth._isolate(key_directory,destination[1],key_expected=(keys['key_directory_device'],keys['key_directory_inode']),evidence_expected=(destination[3],destination[4]))
            with closing(restore_lab._connect(backup)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Backup identity differs.')
            wanted=(str(backup),checksum,_canonical(binding))
            existing=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM group_checkout_reconstruction_policy_v1 WHERE id=1').fetchone()
            if existing:
                if tuple(existing)!=wanted:raise dest.EvidenceError('Group reconstruction policy already configured.')
                return {'status':'ALREADY_ENABLED'}
            db.execute('INSERT INTO group_checkout_reconstruction_policy_v1 VALUES(1,?,?,?)',wanted)
    return {'status':'ENABLED'}


def _checkout(db,group,checkout):
    return db.execute('SELECT * FROM group_fractional_checkouts_v1 WHERE group_id=? AND checkout_id=?',(group,checkout)).fetchone()


def capture_before(db,uid,group,checkout,revision,current,now):
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM group_checkout_reconstruction_policy_v1 WHERE id=1').fetchone()
    if not policy:return None
    binding=getattr(db,'recovery_binding',None)
    if not db.in_transaction or _canonical(binding)!=policy[2] or restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Group backup authority changed.')
    covered=False
    try:
        from backend import group_fractional_checkout as fractional
        with closing(_historical(policy[0],binding,write=True)) as saved:
            saved.execute('BEGIN')
            if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Backup identity differs.')
            prior=_checkout(saved,group,checkout);live=_checkout(db,group,checkout)
            confirmation=prior[11] if prior else None
            saved_confirmation=saved.execute('SELECT snapshot,expires_at,consumed FROM confirmations WHERE token_hash=? AND user_id=?',(confirmation,uid)).fetchone()
            live_confirmation=db.execute('SELECT snapshot,expires_at,consumed FROM confirmations WHERE token_hash=? AND user_id=?',(confirmation,uid)).fetchone()
            covered=bool(prior and prior==live and saved_confirmation and saved_confirmation==live_confirmation
                and saved_confirmation[0]==prior[5] and saved_confirmation[2]==0 and now<saved_confirmation[1]
                and fractional._capture(saved,uid,group,revision,now=now)==current)
    except (ValueError,TypeError,KeyError):covered=False
    except Exception as error:
        from backend.collaborative_groups import GroupConflict
        if isinstance(error,GroupConflict):covered=False
        else:raise
    if restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Group backup changed.')
    return {'backup_path':policy[0],'backup_sha256':policy[1],'binding':binding,'covered':covered}


def capture_committed(db,uid,group,checkout,order,confirmation,now,before):
    if before is None:return
    if not db.in_transaction:raise dest.EvidenceError('Group capture requires a transaction.')
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM group_checkout_reconstruction_policy_v1 WHERE id=1').fetchone()
    if not policy or tuple(policy)!=(before['backup_path'],before['backup_sha256'],_canonical(before['binding'])) or restore_lab._hash(before['backup_path'])!=before['backup_sha256']:
        raise dest.EvidenceError('Group backup authority changed.')
    from backend import group_fractional_checkout as fractional
    event=db.execute("SELECT event_id FROM group_order_outbox_v1 WHERE order_id=? AND state='PENDING'",(order,)).fetchone()
    lifecycle=db.execute("SELECT event_id FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=1 AND kind='PLACED'",(order,uid)).fetchone()
    if not event or not lifecycle or not fractional._committed(db,group,checkout,order,uid,confirmation):raise dest.EvidenceError('Committed group outcome unavailable.')
    body={'schema_version':1,'user_id':uid,'group_id':group,'checkout_id':checkout,
          'before':{'binding':before['binding'],'backup_sha256':before['backup_sha256']}}
    if before['covered']:body.update(order_id=order,confirmation_hash=confirmation,placed_at=now,group_event_id=event[0],lifecycle_event_id=lifecycle[0])
    else:body['coverage']='PRECONDITIONS_NOT_IN_BACKUP'
    _validate(body)
    cursor=db.execute('INSERT INTO group_checkout_reconstruction_evidence_v1(group_id,checkout_id,payload,payload_sha256) VALUES(?,?,?,?)',(group,checkout,_canonical(body),_hash(body)))
    from backend import ordered_reconstruction
    ordered_reconstruction.capture(db,'group_checkout',cursor.lastrowid,_id(group,checkout),_hash(body),body['before'],bool(body.get('coverage')))


def _validate(body):
    try:
        common={'schema_version','user_id','group_id','checkout_id','before'};gap=body.get('coverage')=='PRECONDITIONS_NOT_IN_BACKUP'
        extra={'coverage'} if gap else {'order_id','confirmation_hash','placed_at','group_event_id','lifecycle_event_id'}
        if set(body)!=common|extra or type(body['schema_version']) is not int or body['schema_version']!=1 or type(body['user_id']) is not int or body['user_id']<1:raise ValueError()
        if any(not isinstance(body[k],str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,120}',body[k]) for k in ('group_id','checkout_id')):raise ValueError()
        before=body['before']
        if set(before)!={'binding','backup_sha256'} or not isinstance(before['binding'],dict) or not re.fullmatch('[0-9a-f]{64}',before['backup_sha256']):raise ValueError()
        if not gap and (not isinstance(body['order_id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,120}',body['order_id']) or
            not re.fullmatch('[0-9a-f]{64}',body['confirmation_hash']) or type(body['placed_at']) not in (int,float) or not math.isfinite(body['placed_at']) or
            not re.fullmatch('[0-9a-f]{64}',body['group_event_id']) or not re.fullmatch('[0-9a-f]{32}',body['lifecycle_event_id'])):raise ValueError()
    except (ValueError,TypeError,KeyError):raise dest.EvidenceError('Group evidence invalid.') from None


def export(path,uid,group,checkout,reference,key_directory):
    with closing(connect(path,mode='ro')) as db:
        row=db.execute('SELECT sequence,payload,payload_sha256 FROM group_checkout_reconstruction_evidence_v1 WHERE group_id=? AND checkout_id=?',(group,checkout)).fetchone();policy=dest._policy(db)
        if not row or not policy:raise dest.EvidenceError('Group evidence unavailable.')
        sequence,raw,checksum=row;body=json.loads(raw);_validate(body)
        if (_hash(body)!=checksum or body['user_id']!=uid or body['group_id']!=group or body['checkout_id']!=checkout or
            _canonical(body['before']['binding'])!=policy[5] or _canonical(getattr(db,'recovery_binding',None))!=policy[5]):raise dest.EvidenceError('Group evidence changed or unavailable.')
    identifier=_id(group,checkout);payload=dest._json({'body':body,'sha256':checksum,'authenticity':'UNSIGNED'})+b'\n'
    with auth.publication_guard(reference,policy):dest._write(policy,identifier,payload)
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding'];keys=record.get('cart_evidence_auth_v1');auth._validate_policy(keys)
        if (record['state']!='READY' or (record['deployment'],record['database'],record['epoch'])!=(binding['deployment'],binding['database'],binding['epoch']) or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')!=key_directory):raise dest.EvidenceError('Group signing authority unavailable.')
        stream=record.setdefault('group_checkout_reconstruction_v1',{}).setdefault(policy[0],{'destination_device':policy[3],'destination_inode':policy[4],'entries':{}})
        if (stream['destination_device'],stream['destination_inode'])!=(policy[3],policy[4]):raise dest.EvidenceError('Group destination changed.')
        entries=stream['entries'];entry={'evidence_id':identifier,'sha256':checksum}
        if body.get('coverage'):entry['coverage']='GAP'
        if len(entries)>=1000 and str(sequence) not in entries:raise dest.EvidenceError('Group evidence capacity exhausted.')
        if str(sequence) in entries and entries[str(sequence)]!=entry:raise dest.EvidenceError('Group evidence conflicts.')
        auth.sign_locked(record,keys,policy,body,sequence,identifier,checksum,purpose='twiggy.group-checkout-reconstruction')
        entries[str(sequence)]=entry;restore_lab._write(ref,record)
    return {'status':'GAP_RECORDED' if body.get('coverage') else 'EXPORTED','evidence_id':identifier,'sequence':sequence,'tail':'UNKNOWN','cross_stream_order':'UNKNOWN'}


def _verify_restored(db,body):
    from backend import group_fractional_checkout as fractional
    group,checkout,uid,order=body['group_id'],body['checkout_id'],body['user_id'],body['order_id']
    if not fractional._committed(db,group,checkout,order,uid,body['confirmation_hash']):return False
    revision=db.execute('SELECT group_revision FROM group_fractional_checkouts_v1 WHERE group_id=? AND checkout_id=?',(group,checkout)).fetchone()
    if not revision or db.execute('SELECT state,revision FROM collaborative_groups_v1 WHERE group_id=?',(group,)).fetchone()!=('CLOSED',revision[0]+1):return False
    row=db.execute('SELECT placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(order,uid)).fetchone()
    if row!=(body['placed_at'],None):return False
    if db.execute("SELECT state,last_error FROM order_lifecycle_outbox_v1 WHERE order_id=? AND event_id=? AND sequence=1",(order,body['lifecycle_event_id'])).fetchone()!=('DEAD','RECOVERY_DELIVERY_UNKNOWN'):return False
    if db.execute("SELECT state,last_error FROM group_outbox_delivery_v1 WHERE event_id=?",(body['group_event_id'],)).fetchone()!=('DEAD','RECOVERY_DELIVERY_UNKNOWN'):return False
    return db.execute("SELECT 1 FROM group_order_outbox_v1 WHERE order_id=? AND event_id=?",(order,body['group_event_id'])).fetchone() is not None


def reconstruct_fenced(database,reference,evidence_path,backup_path,key_directory,*,verify_only=False):
    evidence=Path(evidence_path)
    if not evidence.is_absolute() or evidence.is_symlink():raise restore_lab.RecoveryBlocked('Group evidence path invalid.')
    try:
        fd,_=dest._directory(str(evidence.parent))
        try:envelope=json.loads(dest._read(fd,evidence.name))
        finally:os.close(fd)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED':raise ValueError()
        body=envelope['body'];_validate(body);checksum=envelope['sha256'];identifier=_id(body['group_id'],body['checkout_id'])
        if body.get('coverage') or _hash(body)!=checksum or evidence.name!=identifier+'.json':raise ValueError()
    except (OSError,TypeError,ValueError,KeyError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Group evidence invalid or outside coverage.') from None
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding']
        if (record['state']!='RECONCILIATION_REQUIRED' or record.get('backup_sha256')!=body['before']['backup_sha256'] or
            (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1)):
            raise restore_lab.RecoveryBlocked('Group recovery authority differs.')
        matches=[(name,stream,seq) for name,stream in record.get('group_checkout_reconstruction_v1',{}).items()
                 for seq,entry in stream.get('entries',{}).items() if entry=={'evidence_id':identifier,'sha256':checksum}]
        if len(matches)!=1:raise restore_lab.RecoveryBlocked('Group evidence anchor unavailable.')
        stream_id,stream,raw_sequence=matches[0]
        try:
            sequence=int(raw_sequence)
            if str(sequence)!=raw_sequence or not 1<=sequence<=1000 or any(str(i) not in stream['entries'] or stream['entries'][str(i)].get('coverage') for i in range(1,sequence+1)):raise ValueError()
            policy=(stream_id,str(evidence.parent),None,stream['destination_device'],stream['destination_inode'],_canonical(binding))
            auth.verify_locked(record,policy,identifier,checksum,sequence,body,key_directory,required=True,purpose='twiggy.group-checkout-reconstruction')
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
            with closing(restore_lab._connect(backup_path)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError()
        except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Group authentication or backup invalid.') from None
        with closing(_historical(database,binding,write=True)) as db,db,closing(_historical(backup_path,binding,write=True)) as saved:
            from backend import group_fractional_checkout as fractional
            db.execute('PRAGMA foreign_keys=ON');db.execute('BEGIN IMMEDIATE');saved.execute('BEGIN')
            if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']) or db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise restore_lab.RecoveryBlocked('Restored database invalid.')
            for i in range(1,sequence):
                try:
                    entry=stream['entries'][str(i)];prior=db.execute('SELECT payload,payload_sha256 FROM group_checkout_reconstruction_evidence_v1 WHERE sequence=?',(i,)).fetchone()
                    if not prior or prior[1]!=entry['sha256']:raise ValueError()
                    previous=json.loads(prior[0]);_validate(previous)
                    if (previous.get('coverage') or _hash(previous)!=prior[1] or _id(previous['group_id'],previous['checkout_id'])!=entry['evidence_id'] or
                        previous['before']['binding']!=binding or previous['before']['backup_sha256']!=record['backup_sha256']):raise ValueError()
                    auth.verify_locked(record,policy,entry['evidence_id'],prior[1],i,previous,key_directory,required=True,purpose='twiggy.group-checkout-reconstruction')
                    if not _verify_restored(db,previous):raise ValueError()
                except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Earlier group evidence is missing or inconsistent.') from None
            previous=db.execute('SELECT payload_sha256 FROM group_checkout_reconstruction_evidence_v1 WHERE sequence=?',(sequence,)).fetchone()
            if previous:
                if previous[0]!=checksum or not _verify_restored(db,body):raise restore_lab.RecoveryBlocked('Reconstructed group checkout differs.')
                return {'status':'ALREADY_RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN','cross_stream_order':'UNKNOWN'}
            if verify_only:
                raise restore_lab.RecoveryBlocked('Earlier ordered operation has not been reconstructed.')
            group,checkout,uid,order=body['group_id'],body['checkout_id'],body['user_id'],body['order_id']
            try:
                old=_checkout(saved,group,checkout);current=_checkout(db,group,checkout)
                if not old or old!=current:raise ValueError()
                # The backed-up review binds the current verified group facts.
                revision=old[4];facts=fractional._capture(saved,uid,group,revision,now=body['placed_at'])
                if fractional._capture(db,uid,group,revision,now=body['placed_at'])!=facts:raise ValueError()
                if old[11]!=body['confirmation_hash'] or old[12] not in ('REVIEW','HIGH_VALUE') or body['placed_at']>=old[13]:raise ValueError()
                confirmation=saved.execute('SELECT snapshot,expires_at,consumed FROM confirmations WHERE token_hash=? AND user_id=?',(body['confirmation_hash'],uid)).fetchone()
                if not confirmation or confirmation[0]!=old[5] or confirmation[2]!=0 or body['placed_at']>=confirmation[1]:raise ValueError()
                restored_confirmation=db.execute('SELECT snapshot,expires_at,consumed FROM confirmations WHERE token_hash=? AND user_id=?',(body['confirmation_hash'],uid)).fetchone()
                if restored_confirmation!=(confirmation[0],confirmation[1],1):raise ValueError()
                if body['group_event_id']!=sha256(('fractional-group-order-v1:'+order).encode()).hexdigest() or db.execute('SELECT 1 FROM orders WHERE id=? OR confirmation_hash=?',(order,body['confirmation_hash'])).fetchone():raise ValueError()
            except Exception as error:
                if isinstance(error,restore_lab.RecoveryBlocked):raise
                raise restore_lab.RecoveryBlocked('Group checkout preconditions differ.') from None
            db.execute('INSERT INTO orders(id,user_id,confirmation_hash,snapshot,placed_at) VALUES(?,?,?,?,?)',(order,uid,body['confirmation_hash'],old[5],body['placed_at']))
            from backend.group_checkout import _child_id
            for partition in facts['snapshot'].get('restaurant_partitions',[]):
                db.execute('INSERT INTO group_order_partitions_v1 VALUES(?,?,?,?,?)',(order,partition['restaurant_id'],_child_id(order,partition['restaurant_id']),partition['subtotal_paise'],_canonical(partition)))
            db.executemany('INSERT INTO group_order_members_v1 VALUES(?,?,?)',[(order,group,m['user_id']) for m in facts['participants']])
            db.execute("INSERT INTO group_order_outbox_v1 VALUES(?,?,'PENDING',?)",(body['group_event_id'],order,body['placed_at']))
            new_binding=_canonical({'deployment':record['deployment'],'database':record['database'],'epoch':record['epoch']})
            db.execute("INSERT INTO group_outbox_delivery_v1 VALUES(?,1,'DEAD',NULL,1,NULL,?,1,0,NULL,'RECOVERY_DELIVERY_UNKNOWN')",(body['group_event_id'],new_binding))
            if db.execute("UPDATE order_lifecycle_outbox_v1 SET event_id=?,state='DEAD',last_error='RECOVERY_DELIVERY_UNKNOWN' WHERE order_id=? AND user_id=? AND sequence=1 AND kind='PLACED' AND state='PENDING'",(body['lifecycle_event_id'],order,uid)).rowcount!=1:raise restore_lab.RecoveryBlocked('Lifecycle event cannot be fenced.')
            if db.execute("UPDATE collaborative_groups_v1 SET state='CLOSED',revision=revision+1 WHERE group_id=? AND revision=? AND state='ACTIVE'",(group,revision)).rowcount!=1:raise restore_lab.RecoveryBlocked('Group changed.')
            if db.execute("UPDATE group_fractional_checkouts_v1 SET state='COMMITTED',order_id=? WHERE group_id=? AND checkout_id=? AND state IN ('REVIEW','HIGH_VALUE')",(order,group,checkout)).rowcount!=1:raise restore_lab.RecoveryBlocked('Checkout changed.')
            db.execute('INSERT INTO group_checkout_reconstruction_evidence_v1(sequence,group_id,checkout_id,payload,payload_sha256) VALUES(?,?,?,?,?)',(sequence,group,checkout,_canonical(body),checksum))
            if not _verify_restored(db,body) or restore_lab._hash(backup_path)!=record['backup_sha256']:raise restore_lab.RecoveryBlocked('Group reconstruction failed verification.')
        return {'status':'RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN','cross_stream_order':'UNKNOWN'}


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Manage backup-bound signed group checkout reconstruction; never reopens admission.')
    parser.add_argument('action',choices=('enable','export','reconstruct'))
    parser.add_argument('--database',required=True);parser.add_argument('--reference',required=True);parser.add_argument('--key-directory',required=True)
    parser.add_argument('--backup');parser.add_argument('--evidence');parser.add_argument('--user',type=int);parser.add_argument('--group');parser.add_argument('--checkout')
    args=parser.parse_args()
    if args.action=='enable':
        if not args.backup:parser.error('enable requires --backup')
        result=enable(args.database,args.backup,args.reference,args.key_directory)
    elif args.action=='export':
        if not args.user or not args.group or not args.checkout:parser.error('export requires --user, --group and --checkout')
        result=export(args.database,args.user,args.group,args.checkout,args.reference,args.key_directory)
    else:
        if not args.backup or not args.evidence:parser.error('reconstruct requires --backup and --evidence')
        result=reconstruct_fenced(args.database,args.reference,args.evidence,args.backup,args.key_directory)
    print(_canonical(result))


if __name__=='__main__':main()
