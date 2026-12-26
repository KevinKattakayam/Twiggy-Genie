"""Opt-in single-host admission for enrolled SQLite databases.

This is an intermediate integration, not a supported production restore
procedure. Every admitted connection holds a shared recovery lock until close.
The external reference must be explicitly configured and previously enrolled.
"""
import os
from pathlib import Path
import sqlite3
from backend import restore_lab


class GuardedConnection(sqlite3.Connection):
    recovery_binding = None
    _recovery_lock = None

    def close(self):
        try:
            return super().close()
        finally:
            lock = self._recovery_lock
            self._recovery_lock = None
            if lock is not None:
                lock.__exit__(None, None, None)


def connect(path, *, mode='create', timeout=10):
    from backend.storage_config import require_sqlite
    require_sqlite()
    if mode not in ('create','rw','ro'):
        raise ValueError('Invalid database mode')
    reference=os.environ.get('TWIGGY_RECOVERY_REFERENCE')
    lock=None; db=None
    try:
        if reference:
            candidate=restore_lab._lock(reference,False)
            ref=candidate.__enter__()
            lock=candidate
            record=restore_lab._read(ref)
            if record['state']!='READY':
                raise restore_lab.RecoveryBlocked('Restoration requires reconciliation')
        if mode=='create':
            db=sqlite3.connect(path,timeout=timeout,factory=GuardedConnection)
        else:
            uri=Path(path).resolve().as_uri()+'?mode='+mode
            db=sqlite3.connect(uri,uri=True,timeout=timeout,factory=GuardedConnection)
        enrolled=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='restore_lab_identity'").fetchone()
        if reference:
            if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']):
                raise restore_lab.RecoveryBlocked('Recovery identity mismatch')
            db.recovery_binding={'deployment':record['deployment'],'database':record['database'],'epoch':record['epoch']}
            db._recovery_lock=lock
            lock=None
        elif enrolled:
            raise restore_lab.RecoveryBlocked('Enrolled database requires its external recovery reference')
        db.execute('PRAGMA foreign_keys = ON')
        return db
    except BaseException:
        if db is not None:db.close()
        if lock is not None:lock.__exit__(None,None,None)
        raise


def require_admitted(db):
    """Reject caller-owned connections that bypass configured recovery admission."""
    configured=bool(os.environ.get('TWIGGY_RECOVERY_REFERENCE'))
    enrolled=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='restore_lab_identity'").fetchone()
    if configured or enrolled:
        if not isinstance(db,GuardedConnection) or db._recovery_lock is None or not isinstance(db.recovery_binding,dict):
            raise restore_lab.RecoveryBlocked('An admitted database connection is required')
        binding=db.recovery_binding
        if restore_lab._metadata(db)!=(binding.get('deployment'),binding.get('database'),binding.get('epoch')):
            raise restore_lab.RecoveryBlocked('Recovery identity mismatch')
    return getattr(db,'recovery_binding',None)
