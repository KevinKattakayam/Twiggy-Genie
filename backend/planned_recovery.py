"""Narrow planned-recovery pilot for the enrolled single-host SQLite simulator.

The only implemented resolution *cancels* the requested rollback by adopting
an independently captured, quiescent pre-restore snapshot. It never replays an
operation and does not resolve disaster recovery or external commerce outcomes.
This pilot is not a production restoration procedure.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import tempfile
from backend import restore_lab as authority

Blocked=authority.RecoveryBlocked
MAX_OPERATIONS=10000


def _pilot(database,reference):
    """The unaccepted pilot is restricted to explicit disposable /tmp state."""
    if os.environ.get('TWIGGY_PLANNED_RECOVERY_PILOT')!='synthetic-only':
        raise Blocked('Planned recovery pilot requires explicit synthetic-only mode')
    root=Path('/tmp').resolve()
    if not Path(database).resolve().is_relative_to(root) or not Path(reference).resolve().is_relative_to(root):
        raise Blocked('Planned recovery pilot requires disposable /tmp paths')


def _folder(ref):
    folder=ref.parent/'planned-evidence'
    try:folder.mkdir(mode=0o700)
    except FileExistsError:pass
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
        raise Blocked('Invalid evidence directory')
    return folder


def _path(ref,name):
    if not isinstance(name,str) or not name.endswith('.sqlite') or len(name)!=39 or any(c not in '0123456789abcdef' for c in name[:-7]):
        raise Blocked('Invalid evidence identity')
    path=_folder(ref)/name
    if path.is_symlink() or not path.is_file():raise Blocked('Evidence unavailable')
    info=path.stat()
    if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600:raise Blocked('Invalid evidence permissions')
    return path


def _snapshot(source,ref):
    folder=_folder(ref);name=secrets.token_hex(16)+'.sqlite';path=folder/name
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);os.close(fd)
    try:
        with closing(authority._connect(source)) as src, closing(sqlite3.connect(path)) as dest:
            # This pilot supports rollback-journal SQLite only; do not move a
            # WAL database or silently remove any sidecar files.
            if src.execute('PRAGMA journal_mode').fetchone()[0].lower() != 'delete':
                raise Blocked('Unsupported SQLite journal mode')
            src.backup(dest)
            if dest.execute('PRAGMA journal_mode').fetchone()[0].lower() != 'delete':
                raise Blocked('Unsupported snapshot journal mode')
            if dest.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise Blocked('Snapshot integrity failed')
            identity=authority._metadata(dest)
            row=dest.execute('SELECT generation,revision FROM catalog_revision_state WHERE id=1').fetchone()
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)
        fd=os.open(folder,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        if not identity or not row:raise Blocked('Snapshot identity unavailable')
        return {'name':name,'sha256':authority._hash(path),'deployment':identity[0],
                'database':identity[1],'epoch':identity[2],'catalog_generation':row[0],'catalog_revision':row[1]}
    except BaseException:
        path.unlink(missing_ok=True);raise


def _validate(ref,info,record,*,current_epoch=False):
    if not isinstance(info,dict):raise Blocked('Snapshot evidence unavailable')
    path=_path(ref,info.get('name'))
    if authority._hash(path)!=info.get('sha256'):raise Blocked('Snapshot evidence changed')
    if (info.get('deployment'),info.get('database'))!=(record['deployment'],record['database']):raise Blocked('Snapshot identity mismatch')
    if type(info.get('epoch')) is not int or info['epoch']<0 or info['epoch']>record['epoch']:
        raise Blocked('Snapshot epoch invalid')
    if current_epoch and info['epoch']!=record['epoch']:raise Blocked('Snapshot epoch mismatch')
    with closing(authority._connect(path)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',) or authority._metadata(db)!=(info['deployment'],info['database'],info['epoch']):
            raise Blocked('Snapshot integrity invalid')
        if db.execute('SELECT generation,revision FROM catalog_revision_state WHERE id=1').fetchone()!=(info.get('catalog_generation'),info.get('catalog_revision')):
            raise Blocked('Snapshot catalog mismatch')
    return path


def create_backup(database,reference):
    """Create one consistent, identity-bound backup under the exclusive fence."""
    _pilot(database,reference)
    with authority._lock(reference,True) as ref:
        record=authority._read(ref)
        if record['state']!='READY':raise Blocked('Recovery is not ready')
        with closing(authority._connect(database)) as db:
            if authority._metadata(db)!=(record['deployment'],record['database'],record['epoch']):raise Blocked('Database identity mismatch')
        backup=_snapshot(database,ref)
        _validate(ref,backup,record,current_epoch=True)
        record['planned_backup']=backup;authority._write(ref,record)
        return dict(backup)


def prepare(database,reference,backup_name):
    """Preserve quiescent current state, advance epoch, and fence operations."""
    _pilot(database,reference)
    with authority._lock(reference,True) as ref:
        record=authority._read(ref)
        if record['state']!='READY':raise Blocked('Recovery is not ready')
        backup=record.get('planned_backup')
        if not isinstance(backup,dict) or backup.get('name')!=backup_name:raise Blocked('Unknown backup')
        _validate(ref,backup,record)
        with closing(authority._connect(database)) as db:
            if authority._metadata(db)!=(record['deployment'],record['database'],record['epoch']):raise Blocked('Database identity mismatch')
        preserved=_snapshot(database,ref)
        _validate(ref,preserved,record,current_epoch=True)
        record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,
                      backup_sha256=backup['sha256'],pre_restore_snapshot=preserved,
                      recovery_action='PLANNED_ROLLBACK')
        authority._write(ref,record)
        return {'epoch':record['epoch'],'state':record['state'],'backup':backup,'pre_restore_snapshot':preserved}


def install(database,reference):
    _pilot(database,reference)
    with authority._lock(reference,False) as ref:
        record=authority._read(ref)
        if record['state'] not in ('RESTORE_PREPARED','RESTORE_IN_PROGRESS'):raise Blocked('No prepared restoration')
        backup=_validate(ref,record.get('planned_backup'),record)
    # resume rechecks the same digest and acquires the exclusive lock itself.
    return authority.resume(database,reference,backup)


def _unknowns(db):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")};out={}
    if 'cart_dispatch_v1' in tables:
        out['cart_pending']=db.execute("""SELECT count(*) FROM cart_dispatch_v1 d WHERE d.state IN ('PREPARED','DISPATCH_PENDING','COMMITTED_PENDING_ACK') AND NOT EXISTS
          (SELECT 1 FROM cart_operations_v1 o WHERE o.user_id=d.user_id AND o.operation_id=d.operation_id AND o.request_hash=d.request_hash)""").fetchone()[0]
    if 'contract_attempts' in tables:out['contract_unknown']=db.execute('SELECT count(*) FROM contract_attempts WHERE outcome IS NULL').fetchone()[0]
    if 'genie_recovery' in tables:
        out['placement_unknown']=db.execute('SELECT count(*) FROM genie_recovery r WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.user_id=r.user_id AND o.confirmation_hash=r.confirmation_hash)').fetchone()[0]
    if 'cart_outbox_v1' in tables:out['outbox_processing']=db.execute("SELECT count(*) FROM cart_outbox_v1 WHERE state='PROCESSING'").fetchone()[0]
    return out


def _commits(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cart_operations_v1'").fetchone():return set()
    rows=db.execute('SELECT user_id,operation_id,request_hash,result_version FROM cart_operations_v1 LIMIT ?', (MAX_OPERATIONS+1,)).fetchall()
    if len(rows)>MAX_OPERATIONS:raise Blocked('Operation evidence exceeds review limit')
    return set(rows)


def _orders(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orders'").fetchone():return set()
    rows=db.execute('SELECT user_id,id,confirmation_hash FROM orders LIMIT ?', (MAX_OPERATIONS+1,)).fetchall()
    if len(rows)>MAX_OPERATIONS:raise Blocked('Order evidence exceeds review limit')
    return set(rows)


def review(database,reference):
    """Persist a review of an explicit cancellation of the historical rollback."""
    _pilot(database,reference)
    with authority._lock(reference,True) as ref:
        record=authority._read(ref)
        if record['state']!='RECONCILIATION_REQUIRED':raise Blocked('Restoration not awaiting review')
        before=_validate(ref,record.get('pre_restore_snapshot'),record)
        backup=_validate(ref,record.get('planned_backup'),record)
        with closing(authority._connect(before)) as saved, closing(authority._connect(backup)) as prior, closing(authority._connect(database)) as current:
            if authority._metadata(current)!=(record['deployment'],record['database'],record['epoch']):raise Blocked('Restored identity mismatch')
            unknown=_unknowns(saved);added=_commits(saved)-_commits(prior);orders=_orders(saved)-_orders(prior)
        plan={'version':1,'action':'CANCEL_ROLLBACK_ADOPT_PRE_RESTORE','epoch':record['epoch'],
              'pre_restore_sha256':record['pre_restore_snapshot']['sha256'],'backup_sha256':record['planned_backup']['sha256'],
              'restored_sha256':authority._hash(database),'unknown':unknown,'post_backup_commits':len(added),'post_backup_orders':len(orders)}
        digest=sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        record['recovery_review']={'plan':plan,'digest':digest};authority._write(ref,record)
        return {'plan':plan,'review_digest':digest,'can_apply':not any(unknown.values()),'committed_operations':sorted(added),'committed_orders':sorted(orders)}


def cancel_rollback_and_adopt(database,reference,review_digest):
    """Apply a reviewed exact snapshot; no operation replay or arbitrary override."""
    _pilot(database,reference)
    database=Path(database)
    with authority._lock(reference,True) as ref:
        record=authority._read(ref)
        if record['state'] not in ('RECONCILIATION_REQUIRED','RECONCILING'):raise Blocked('No reviewed restoration')
        review=record.get('recovery_review');plan=review.get('plan') if isinstance(review,dict) else None
        if not isinstance(plan,dict) or review.get('digest')!=review_digest or sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()!=review_digest:
            raise Blocked('Review is missing or stale')
        saved=_validate(ref,record.get('pre_restore_snapshot'),record)
        _validate(ref,record.get('planned_backup'),record)
        if plan.get('epoch')!=record['epoch'] or plan.get('pre_restore_sha256')!=record['pre_restore_snapshot']['sha256'] or plan.get('backup_sha256')!=record['planned_backup']['sha256']:
            raise Blocked('Review binding changed')
        if any(Path(str(database)+suffix).exists() for suffix in ('-wal','-shm','-journal')):raise Blocked('Database sidecars require separate recovery')
        with closing(authority._connect(saved)) as src:
            if _unknowns(src)!=plan.get('unknown') or any(_unknowns(src).values()):raise Blocked('Unresolved operations require evidence')
        if record['state']=='RECONCILIATION_REQUIRED' and authority._hash(database)!=plan.get('restored_sha256'):
            raise Blocked('Restored database changed after review')
        record['state']='RECONCILING';authority._write(ref,record)
        fd,temp=tempfile.mkstemp(prefix='.adopt-',dir=database.parent);os.close(fd)
        try:
            with closing(authority._connect(saved)) as src, closing(sqlite3.connect(temp)) as dest:
                src.backup(dest)
                with dest:
                    dest.execute('UPDATE restore_lab_identity SET epoch=? WHERE id=1',(record['epoch'],))
                    tables={r[0] for r in dest.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'cart_proposals' in tables:dest.execute('UPDATE cart_proposals SET consumed=1 WHERE consumed=0')
                    if 'confirmations' in tables:dest.execute('UPDATE confirmations SET consumed=1 WHERE consumed=0')
                    if 'cart_dispatch_v1' in tables:
                        dest.execute("""UPDATE cart_dispatch_v1 SET state='COMMITTED' WHERE state='COMMITTED_PENDING_ACK' AND EXISTS
                           (SELECT 1 FROM cart_operations_v1 o WHERE o.user_id=cart_dispatch_v1.user_id AND o.operation_id=cart_dispatch_v1.operation_id AND o.request_hash=cart_dispatch_v1.request_hash)""")
                if dest.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise Blocked('Reconciled snapshot invalid')
            fd=os.open(temp,os.O_RDONLY);os.fsync(fd);os.close(fd);os.replace(temp,database)
            fd=os.open(database.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
            record['state']='READY';record['last_resolution']={'action':plan['action'],'review_digest':review_digest,'epoch':record['epoch']}
            authority._write(ref,record)
            return dict(record['last_resolution'])
        finally:
            if os.path.exists(temp):os.unlink(temp)
