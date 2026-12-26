"""Experimental single-host restoration protocol; NOT integrated with the app.

Every participant must hold the advisory lock returned by ``admission`` for
its complete database operation. Existing production entrypoints do not yet do
so. Consequently these APIs are for disposable synthetic databases only and
must not be used as an operational recovery procedure.
"""
from contextlib import contextmanager, closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import tempfile


class RecoveryBlocked(RuntimeError):
    pass


def _directory(reference):
    ref=Path(reference)
    if not ref.is_absolute() or ref.is_symlink(): raise RecoveryBlocked('Invalid recovery reference')
    parent=ref.parent
    info=parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise RecoveryBlocked('Recovery directory must be owner-only')
    return ref


@contextmanager
def _lock(reference, exclusive):
    ref=_directory(reference)
    fd=os.open(str(ref)+'.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600:
            raise RecoveryBlocked('Invalid recovery lock')
        fcntl.flock(fd,fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield ref
    finally:
        os.close(fd)


def _read(ref):
    try:
        fd=os.open(ref,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,'r') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600:
                raise RecoveryBlocked('Invalid recovery reference permissions')
            data=json.load(stream)
        if (not isinstance(data,dict) or data.get('version')!=1
            or data.get('state') not in ('READY','RESTORE_PREPARED','RESTORE_IN_PROGRESS','RECONCILIATION_REQUIRED','RECONCILING')
            or not isinstance(data.get('deployment'),str) or len(data['deployment'])!=32
            or not isinstance(data.get('database'),str) or len(data['database'])!=32
            or type(data.get('epoch')) is not int or data['epoch']<0):
            raise RecoveryBlocked('Malformed recovery reference')
        return data
    except (OSError,ValueError,TypeError,KeyError):
        raise RecoveryBlocked('Recovery reference unavailable or malformed') from None


def _write(ref,record):
    fd,name=tempfile.mkstemp(prefix='.recovery-',dir=ref.parent)
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'w') as output:
            json.dump(record,output,sort_keys=True,separators=(',',':'));output.flush();os.fsync(output.fileno())
        os.replace(name,ref)
        dfd=os.open(ref.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(dfd)
        finally:os.close(dfd)
    finally:
        if os.path.exists(name):os.unlink(name)


def _connect(path):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file(): raise RecoveryBlocked('Invalid database')
    return sqlite3.connect(path.resolve().as_uri()+'?mode=rw',uri=True,timeout=10)


def _metadata(db):
    try:
        row=db.execute('SELECT deployment,database_id,epoch FROM restore_lab_identity WHERE id=1').fetchone()
        if not row or len(row)!=3:return None
        return row
    except sqlite3.Error:return None


def initialize(database, reference):
    """Explicitly enroll an existing disposable database; never auto-enroll."""
    with _lock(reference,True) as ref:
        if ref.exists(): raise RecoveryBlocked('Recovery reference already exists')
        with closing(_connect(database)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='restore_lab_identity'").fetchone():
                raise RecoveryBlocked('Database already enrolled')
            record={'version':1,'deployment':secrets.token_hex(16),'database':secrets.token_hex(16),'epoch':0,'state':'READY'}
            db.execute('CREATE TABLE restore_lab_identity(id INTEGER PRIMARY KEY CHECK(id=1),deployment TEXT NOT NULL,database_id TEXT NOT NULL,epoch INTEGER NOT NULL)')
            db.execute('INSERT INTO restore_lab_identity VALUES(1,?,?,?)',(record['deployment'],record['database'],record['epoch']))
        # A crash here leaves a database without a reference, which blocks.
        _write(ref,record)
        return record.copy()


@contextmanager
def admission(database, reference):
    """Hold shared lock and yield a validated connection for one operation."""
    with _lock(reference,False) as ref:
        record=_read(ref)
        if record['state']!='READY': raise RecoveryBlocked('Restoration requires reconciliation')
        with closing(_connect(database)) as db:
            if _metadata(db)!=(record['deployment'],record['database'],record['epoch']):
                raise RecoveryBlocked('Recovery identity mismatch')
            yield db


def backup(database,reference,destination):
    destination=Path(destination)
    if destination.exists() or destination.is_symlink() or not destination.is_absolute():
        raise RecoveryBlocked('Backup destination must be new')
    with admission(database,reference) as source:
        fd=os.open(destination,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
        try:
            with closing(sqlite3.connect(destination)) as target:source.backup(target)
            fd=os.open(destination,os.O_RDONLY|os.O_NOFOLLOW)
            try:os.fsync(fd)
            finally:os.close(fd)
            return _hash(destination)
        except BaseException:
            destination.unlink(missing_ok=True);raise


def _hash(path):
    h=hashlib.sha256()
    with open(path,'rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def prepare(database,reference,backup_path):
    """Advance the external epoch first; normal admissions now fail closed."""
    backup_path=Path(backup_path)
    with _lock(reference,True) as ref:
        record=_read(ref)
        if record['state']!='READY':raise RecoveryBlocked('Recovery already pending')
        with closing(_connect(database)) as db:
            if _metadata(db)!=(record['deployment'],record['database'],record['epoch']):raise RecoveryBlocked('Recovery identity mismatch')
        with closing(_connect(backup_path)) as saved:
            identity=_metadata(saved)
            if not identity or identity[:2]!=(record['deployment'],record['database']) or type(identity[2]) is not int or identity[2]>record['epoch']:
                raise RecoveryBlocked('Backup identity mismatch')
        record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=_hash(backup_path))
        _write(ref,record)
        return record.copy()


def resume(database,reference,backup_path):
    """Install the same validated backup and block until human reconciliation.

    An interrupted installation can be repeated because admissions remain
    fenced. This lab intentionally provides no automatic reconciliation.
    """
    database=Path(database);backup_path=Path(backup_path)
    with _lock(reference,True) as ref:
        record=_read(ref)
        if record['state'] not in ('RESTORE_PREPARED','RESTORE_IN_PROGRESS'):raise RecoveryBlocked('No prepared restore')
        if not backup_path.is_absolute() or backup_path.is_symlink() or _hash(backup_path)!=record.get('backup_sha256'):
            raise RecoveryBlocked('Prepared backup differs')
        # Never remove possible SQLite sidecars: they may contain committed data.
        if any(Path(str(database)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
            raise RecoveryBlocked('Database sidecars require separate recovery')
        record['state']='RESTORE_IN_PROGRESS';_write(ref,record)
        fd,temp=tempfile.mkstemp(prefix='.restore-',dir=database.parent);os.close(fd)
        try:
            with closing(_connect(backup_path)) as saved, closing(sqlite3.connect(temp)) as target:
                identity=_metadata(saved)
                if not identity or identity[:2]!=(record['deployment'],record['database']) or identity[2]>=record['epoch']:
                    raise RecoveryBlocked('Backup identity mismatch')
                saved.backup(target)
                with target:
                    target.execute('UPDATE restore_lab_identity SET epoch=? WHERE id=1',(record['epoch'],))
                    tables={r[0] for r in target.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'cart_proposals' in tables:target.execute('UPDATE cart_proposals SET consumed=1 WHERE consumed=0')
                    if 'confirmations' in tables:target.execute('UPDATE confirmations SET consumed=1 WHERE consumed=0')
            fd=os.open(temp,os.O_RDONLY);os.fsync(fd);os.close(fd)
            os.replace(temp,database)
            dfd=os.open(database.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(dfd)
            finally:os.close(dfd)
            record['state']='RECONCILIATION_REQUIRED';_write(ref,record)
            return record.copy()
        finally:
            if os.path.exists(temp):os.unlink(temp)
