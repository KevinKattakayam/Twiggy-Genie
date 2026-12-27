"""Authenticated, explicitly exported reconstruction of one cancellation.

Only identified local SQLite cancellations of orders present in the bound
backup are reconstructable. Orders absent from that backup may still be
cancelled, but produce a non-reconstructable coverage gap that blocks later
reconstruction across it. Capture shares the cancellation transaction; export
is a separate operator action. An unknown, unexported tail cannot be detected.
Recovery applies captured facts, never a customer request, and stays fenced.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import time

from backend import cart_lifecycle, evidence_auth_v14 as auth, order_evidence_export as dest, restore_lab
from backend.dev_api import connect


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def _digest(value):
    return sha256(_canonical(value).encode()).hexdigest()


def _id(uid,operation):
    return sha256(('cancel-reconstruction-v1:'+str(uid)+':'+operation).encode()).hexdigest()[:32]


def enable(path,backup_path,reference,key_directory):
    """Opt in to capture against an existing enrolled, authenticated backup."""
    backup=Path(backup_path)
    if not backup.is_absolute() or backup.is_symlink() or not backup.is_file():raise dest.EvidenceError('Backup unavailable.')
    digest=restore_lab._hash(backup)
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);policy=record.get('cart_evidence_auth_v1')
        auth._validate_policy(policy)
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
            row=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM cancel_reconstruction_policy_v1 WHERE id=1').fetchone()
            wanted=(str(backup),digest,_canonical(binding))
            if row:
                if tuple(row)!=wanted:raise dest.EvidenceError('Cancellation evidence policy already configured.')
                return {'status':'ALREADY_ENABLED'}
            db.execute('INSERT INTO cancel_reconstruction_policy_v1 VALUES(1,?,?,?)',wanted)
    return {'status':'ENABLED'}


def capture(db,uid,operation,workflow,order,before,cancelled_at):
    """Capture in the same transaction as the committed cancellation."""
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM cancel_reconstruction_policy_v1 WHERE id=1').fetchone()
    if not policy:return
    if not db.in_transaction:raise dest.EvidenceError('Cancellation capture requires transaction.')
    binding=getattr(db,'recovery_binding',None)
    if _canonical(binding)!=policy[2] or restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Cancellation backup authority changed.')
    with closing(restore_lab._connect(policy[0])) as saved:
        base=saved.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(order,uid)).fetchone()
        if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']):raise dest.EvidenceError('Cancellation backup identity differs.')
        if base is None and saved.execute('SELECT 1 FROM orders WHERE id=?',(order,)).fetchone():raise dest.EvidenceError('Order ownership differs from the configured backup.')
        if base is not None and base!=before:raise dest.EvidenceError('Order differs from the configured backup.')
    if restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Cancellation backup changed.')
    from backend import order_cancel_journal
    event=db.execute("SELECT event_id,created_at FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=2 AND kind='CANCELLED'",(order,uid)).fetchone()
    if not event or event[1]!=cancelled_at:raise dest.EvidenceError('Cancellation event unavailable.')
    if base is None:
        # Do not block an otherwise valid cancellation merely because its
        # order was placed after the chosen backup. Record an explicit gap in
        # the same transaction and consume a sequence so no later evidence
        # can silently make the observed stream look complete.
        gap={'schema_version':1,'user_id':uid,'operation_id':operation,
             'coverage':'ORDER_ABSENT_FROM_BACKUP','before':{'binding':binding,'backup_sha256':policy[1]}}
        _validate_gap(gap)
        cursor=db.execute('INSERT INTO cancel_reconstruction_evidence_v1(user_id,operation_id,payload,payload_sha256) VALUES(?,?,?,?)',
                          (uid,operation,_canonical(gap),_digest(gap)))
        from backend import ordered_reconstruction
        ordered_reconstruction.capture(db,'cancellation',cursor.lastrowid,_id(uid,operation),_digest(gap),gap['before'],True)
        return
    body={'schema_version':1,'user_id':uid,'operation_id':operation,'workflow':workflow,'order_id':order,
          'request_hash':order_cancel_journal._fingerprint(workflow,order),'event_id':event[0],
          'before':{'binding':binding,'backup_sha256':policy[1],'placed_at':before[2]},'cancelled_at':cancelled_at}
    _validate(body)
    cursor=db.execute('INSERT INTO cancel_reconstruction_evidence_v1(user_id,operation_id,payload,payload_sha256) VALUES(?,?,?,?)',
                      (uid,operation,_canonical(body),_digest(body)))
    from backend import ordered_reconstruction
    ordered_reconstruction.capture(db,'cancellation',cursor.lastrowid,_id(uid,operation),_digest(body),
                                   {'binding':binding,'backup_sha256':policy[1]},False)


def _validate_gap(body):
    try:
        if (set(body)!={'schema_version','user_id','operation_id','coverage','before'} or
            type(body['schema_version']) is not int or body['schema_version']!=1 or
            type(body['user_id']) is not int or body['user_id']<1 or
            body['coverage']!='ORDER_ABSENT_FROM_BACKUP' or
            set(body['before'])!={'binding','backup_sha256'} or
            not isinstance(body['before']['binding'],dict) or
            not re.fullmatch('[0-9a-f]{64}',body['before']['backup_sha256'])):raise ValueError()
        cart_lifecycle.identity(body['operation_id'])
    except (TypeError,KeyError,ValueError,cart_lifecycle.Conflict):raise dest.EvidenceError('Cancellation coverage gap invalid.') from None


def _validate(body):
    from backend import order_cancel_journal
    try:
        if set(body)!={'schema_version','user_id','operation_id','workflow','order_id','request_hash','event_id','before','cancelled_at'} or type(body['schema_version']) is not int or body['schema_version']!=1:raise ValueError()
        uid=body['user_id'];op=body['operation_id'];cart_lifecycle.identity(op)
        before=body['before'];binding=before['binding']
        if (type(uid) is not int or uid<1 or set(before)!={'binding','backup_sha256','placed_at'} or not isinstance(binding,dict) or
            not re.fullmatch('[0-9a-f]{64}',before['backup_sha256']) or not re.fullmatch('[0-9a-f]{32}',body['event_id']) or
            type(before['placed_at']) not in (int,float) or type(body['cancelled_at']) not in (int,float) or
            not math.isfinite(before['placed_at']) or not math.isfinite(body['cancelled_at']) or body['cancelled_at']<before['placed_at'] or
            body['request_hash']!=order_cancel_journal._fingerprint(body['workflow'],body['order_id'])):raise ValueError()
    except (TypeError,KeyError,ValueError,cart_lifecycle.Conflict):raise dest.EvidenceError('Cancellation evidence invalid.') from None


def export(path,uid,operation,reference,key_directory):
    """Publish signed evidence, or explicitly sign and anchor a coverage gap."""
    cart_lifecycle.identity(operation)
    with closing(connect(path,mode='ro')) as db:
        row=db.execute('SELECT sequence,payload,payload_sha256 FROM cancel_reconstruction_evidence_v1 WHERE user_id=? AND operation_id=?',(uid,operation)).fetchone()
        policy=dest._policy(db)
        if not row or not policy:raise dest.EvidenceError('Cancellation evidence unavailable.')
        sequence,raw,digest=row;body=json.loads(raw)
        gap=body.get('coverage')=='ORDER_ABSENT_FROM_BACKUP' if isinstance(body,dict) else False
        (_validate_gap if gap else _validate)(body)
        if (_digest(body)!=digest or body['user_id']!=uid or body['operation_id']!=operation or
            _canonical(body['before']['binding'])!=policy[5] or _canonical(getattr(db,'recovery_binding',None))!=policy[5]):raise dest.EvidenceError('Cancellation evidence changed.')
    identifier=_id(uid,operation);payload=dest._json({'body':body,'sha256':digest,'authenticity':'UNSIGNED'})+b'\n'
    with auth.publication_guard(reference,policy):dest._write(policy,identifier,payload)
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding'];a=record.get('cart_evidence_auth_v1');auth._validate_policy(a)
        if (record['state']!='READY' or (record['deployment'],record['database'],record['epoch'])!=(binding['deployment'],binding['database'],binding['epoch']) or
            os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')!=key_directory):raise dest.EvidenceError('Cancellation signing authority unavailable.')
        streams=record.setdefault('cancel_reconstruction_v1',{});stream=streams.setdefault(policy[0],{'destination_device':policy[3],'destination_inode':policy[4],'entries':{}})
        if (stream['destination_device'],stream['destination_inode'])!=(policy[3],policy[4]):raise dest.EvidenceError('Cancellation destination changed.')
        entries=stream['entries'];entry={'evidence_id':identifier,'sha256':digest}
        if gap:entry['coverage']='GAP'
        if len(entries)>=1000 and str(sequence) not in entries:raise dest.EvidenceError('Cancellation evidence capacity exhausted.')
        if str(sequence) in entries and entries[str(sequence)]!=entry:raise dest.EvidenceError('Cancellation evidence conflicts.')
        auth.sign_locked(record,a,policy,body,sequence,identifier,digest,purpose='twiggy.cancel-reconstruction')
        entries[str(sequence)]=entry;restore_lab._write(ref,record)
    return {'status':'GAP_RECORDED' if gap else 'EXPORTED','evidence_id':identifier,'sequence':sequence,'tail':'UNKNOWN'}


def reconstruct_fenced(database,reference,evidence_path,backup_path,key_directory,*,verify_only=False):
    """Reconstruct one signed cancellation fact into an already-fenced restore."""
    evidence=Path(evidence_path)
    if not evidence.is_absolute() or evidence.is_symlink():raise restore_lab.RecoveryBlocked('Cancellation evidence path invalid.')
    try:
        fd,_=dest._directory(str(evidence.parent))
        try:envelope=json.loads(dest._read(fd,evidence.name))
        finally:os.close(fd)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED':raise ValueError()
        body=envelope['body'];_validate(body);digest=envelope['sha256'];uid=body['user_id'];operation=body['operation_id']
        identifier=_id(uid,operation)
        if _digest(body)!=digest or evidence.name!=identifier+'.json':raise ValueError()
    except (OSError,TypeError,ValueError,KeyError,dest.EvidenceError):
        raise restore_lab.RecoveryBlocked('Cancellation evidence invalid.') from None
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding']
        if (record['state']!='RECONCILIATION_REQUIRED' or record.get('backup_sha256')!=body['before']['backup_sha256'] or
            (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1)):
            raise restore_lab.RecoveryBlocked('Cancellation recovery authority differs.')
        matches=[]
        for stream_id,stream in record.get('cancel_reconstruction_v1',{}).items():
            for seq,entry in stream.get('entries',{}).items():
                if entry=={'evidence_id':identifier,'sha256':digest}:matches.append((stream_id,stream,seq))
        if len(matches)!=1:raise restore_lab.RecoveryBlocked('Cancellation evidence anchor unavailable.')
        stream_id,stream,raw_sequence=matches[0]
        try:
            sequence=int(raw_sequence)
            if str(sequence)!=raw_sequence or not 1<=sequence<=1000 or any(str(i) not in stream['entries'] for i in range(1,sequence+1)):raise ValueError()
            policy=(stream_id,str(evidence.parent),None,stream['destination_device'],stream['destination_inode'],_canonical(binding))
            auth.verify_locked(record,policy,identifier,digest,sequence,body,key_directory,required=True,purpose='twiggy.cancel-reconstruction')
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
            with closing(restore_lab._connect(backup_path)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError()
                base=saved.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(body['order_id'],uid)).fetchone()
                if not base or base[2]!=body['before']['placed_at'] or base[3] is not None:raise ValueError()
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
        except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError):
            raise restore_lab.RecoveryBlocked('Cancellation authentication or backup invalid.') from None
        with closing(restore_lab._connect(database)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']) or db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise restore_lab.RecoveryBlocked('Restored database invalid.')
            for i in range(1,sequence):
                prior=db.execute('SELECT payload,payload_sha256 FROM cancel_reconstruction_evidence_v1 WHERE sequence=?',(i,)).fetchone()
                try:
                    entry=stream['entries'][str(i)]
                    if not prior or prior[1]!=entry['sha256']:raise ValueError()
                    previous=json.loads(prior[0]);_validate(previous)
                    if (_digest(previous)!=prior[1] or _id(previous['user_id'],previous['operation_id'])!=entry['evidence_id'] or
                        previous['before']['binding']!=binding or previous['before']['backup_sha256']!=record['backup_sha256']):raise ValueError()
                    auth.verify_locked(record,policy,entry['evidence_id'],prior[1],i,previous,key_directory,required=True,purpose='twiggy.cancel-reconstruction')
                    previous_order=db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(previous['order_id'],previous['user_id'])).fetchone()
                    with closing(restore_lab._connect(backup_path)) as saved:
                        previous_base=saved.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(previous['order_id'],previous['user_id'])).fetchone()
                    previous_op=db.execute('SELECT order_id,request_hash,state,cancelled_at FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(previous['user_id'],previous['operation_id'])).fetchone()
                    previous_event=db.execute('SELECT event_id,state FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=2 AND kind=\'CANCELLED\'',(previous['order_id'],previous['user_id'])).fetchone()
                    if not previous_base or previous_base[3] is not None or previous_base[2]!=previous['before']['placed_at'] or previous_order!=(*previous_base[:3],previous['cancelled_at']) or previous_op!=(previous['order_id'],previous['request_hash'],'COMMITTED',previous['cancelled_at']) or previous_event!=(previous['event_id'],'DEAD'):raise ValueError()
                except (OSError,TypeError,KeyError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Earlier cancellation evidence is missing or inconsistent.') from None
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise restore_lab.RecoveryBlocked('Cancellation backup changed during verification.')
            current=db.execute('SELECT id,snapshot,placed_at,cancelled_at FROM orders WHERE id=? AND user_id=?',(body['order_id'],uid)).fetchone()
            prior=db.execute('SELECT payload_sha256 FROM cancel_reconstruction_evidence_v1 WHERE sequence=?',(sequence,)).fetchone()
            if prior:
                journal=db.execute('SELECT order_id,request_hash,state,cancelled_at FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation)).fetchone()
                outbox=db.execute("SELECT event_id,state FROM order_lifecycle_outbox_v1 WHERE order_id=? AND user_id=? AND sequence=2 AND kind='CANCELLED'",(body['order_id'],uid)).fetchone()
                if prior[0]!=digest or not current or current[:3]!=base[:3] or current[3]!=body['cancelled_at'] or journal!=(body['order_id'],body['request_hash'],'COMMITTED',body['cancelled_at']) or outbox!=(body['event_id'],'DEAD'):raise restore_lab.RecoveryBlocked('Reconstructed cancellation differs.')
                return {'status':'ALREADY_RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN'}
            if verify_only:
                raise restore_lab.RecoveryBlocked('Earlier ordered operation has not been reconstructed.')
            if current!=base or db.execute('SELECT 1 FROM order_cancellation_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation)).fetchone():raise restore_lab.RecoveryBlocked('Cancellation precondition differs.')
            if db.execute('UPDATE orders SET cancelled_at=? WHERE id=? AND user_id=? AND cancelled_at IS NULL',(body['cancelled_at'],body['order_id'],uid)).rowcount!=1:raise restore_lab.RecoveryBlocked('Order changed.')
            # The order trigger creates a fresh event ID. Replace it with the
            # captured identity and fence delivery: the original publication
            # outcome is unknown, so recovery must not dispatch it again.
            if db.execute("UPDATE order_lifecycle_outbox_v1 SET event_id=?,state='DEAD',last_error='RECOVERY_DELIVERY_UNKNOWN' WHERE order_id=? AND user_id=? AND sequence=2 AND kind='CANCELLED' AND state='PENDING'",(body['event_id'],body['order_id'],uid)).rowcount!=1:raise restore_lab.RecoveryBlocked('Cancellation event cannot be fenced.')
            new_binding={'deployment':record['deployment'],'database':record['database'],'epoch':record['epoch']}
            db.execute('INSERT INTO order_cancellation_operations_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (uid,operation,body['workflow'],body['order_id'],body['request_hash'],_canonical(new_binding),
                 'recovered-no-worker-authority',1,'recovered-no-bearer-authority','COMMITTED',body['cancelled_at'],body['cancelled_at'],body['cancelled_at']))
            db.execute('INSERT INTO cancel_reconstruction_evidence_v1(sequence,user_id,operation_id,payload,payload_sha256) VALUES(?,?,?,?,?)',
                       (sequence,uid,operation,_canonical(body),digest))
            if db.execute('SELECT cancelled_at FROM orders WHERE id=? AND user_id=?',(body['order_id'],uid)).fetchone()!=(body['cancelled_at'],):raise restore_lab.RecoveryBlocked('Cancellation reconstruction failed verification.')
        with closing(restore_lab._connect(database)) as check:
            if check.execute('PRAGMA integrity_check').fetchone()!=('ok',) or check.execute('SELECT cancelled_at FROM orders WHERE id=? AND user_id=?',(body['order_id'],uid)).fetchone()!=(body['cancelled_at'],):raise restore_lab.RecoveryBlocked('Committed cancellation verification failed.')
        return {'status':'RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','delivery':'RECONCILIATION_REQUIRED','tail':'UNKNOWN'}


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Manage backup-bound signed cancellation reconstruction; never reopens admission.')
    parser.add_argument('action',choices=('enable','export','reconstruct'))
    parser.add_argument('--database',required=True);parser.add_argument('--reference',required=True)
    parser.add_argument('--key-directory',required=True);parser.add_argument('--backup')
    parser.add_argument('--evidence');parser.add_argument('--user',type=int);parser.add_argument('--operation')
    args=parser.parse_args()
    if args.action=='enable':
        if not args.backup:parser.error('enable requires --backup')
        result=enable(args.database,args.backup,args.reference,args.key_directory)
    elif args.action=='export':
        if args.user is None or args.user<1 or not args.operation:parser.error('export requires --user and --operation')
        result=export(args.database,args.user,args.operation,args.reference,args.key_directory)
    else:
        if not args.backup or not args.evidence:parser.error('reconstruct requires --backup and --evidence')
        result=reconstruct_fenced(args.database,args.reference,args.evidence,args.backup,args.key_directory)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
