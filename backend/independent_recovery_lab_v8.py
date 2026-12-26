"""Disposable primary-loss experiment; not a production recovery procedure.

All files are created in a fresh private temporary directory; this module never
accepts a database path and never deletes a caller's database. The evidence and
reference are outside the simulated primary directory but on the same host and
filesystem. They detect loss of *captured* operation identities only. There is
no atomic commit across primary and evidence: a crash after commit and before
capture may leave undetected operations. Provider uncertainty here is a
synthetic marker, not an actual provider attempt or billing record.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from backend import cart_lifecycle, commerce, restore_lab
from backend.dev_api import connect, initialize


FIXTURE = Path(__file__).resolve().parents[1] / 'data/fixtures/restaurants.json'


def _add(path, fixture, operation, workflow, version):
    cart_lifecycle.prepare(path, 1, operation, workflow, 'd4', 1, version)
    cart_lifecycle.dispatch(path, 1, operation)
    return commerce.update_cart(path, 1, fixture, 'd4', 1, 'add', None, None,
                                None, None, False, expected_cart_version=version,
                                operation_id=operation, workflow_id=workflow)


def run(*, damage=None):
    """Run one destructive test exclusively against self-created /tmp files.

    Returns measurements and classifications; leaves the restored database
    fenced and deletes the complete disposable environment on exit. Environment
    mutation makes this appropriate only in a dedicated process, not a server.
    """
    if damage not in (None, 'backup', 'evidence'):
        raise ValueError('Unsupported synthetic fault')
    previous = os.environ.pop('TWIGGY_RECOVERY_REFERENCE', None)
    try:
        with tempfile.TemporaryDirectory(prefix='twiggy-loss-lab-', dir='/tmp') as directory:
            root = Path(directory)
            primary_dir, evidence_dir = root / 'primary', root / 'independent'
            primary_dir.mkdir(mode=0o700); evidence_dir.mkdir(mode=0o700)
            database, reference = primary_dir / 'primary.sqlite', evidence_dir / 'reference.json'
            backup, evidence = evidence_dir / 'backup.sqlite', evidence_dir / 'operations.json'
            fixture = json.loads(FIXTURE.read_text())['restaurants']
            initialize(database)
            with closing(connect(database)) as db, db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',500)")
            commerce.setup(database, fixture)
            enrolled = restore_lab.initialize(database, reference)
            os.environ['TWIGGY_RECOVERY_REFERENCE'] = str(reference)
            _add(database, fixture, 'synthetic_loss_operation_01', 'synthetic_loss_workflow_01', 0)
            if cart_lifecycle.reconcile(database, 1, 'synthetic_loss_operation_01')['status'] != 'COMMITTED':
                raise restore_lab.RecoveryBlocked('Synthetic first operation not committed')
            confirmation = commerce.preview(database, 1, fixture)['confirmation_id']
            confirmation_hash = sha256(confirmation.encode()).hexdigest()
            backup_digest = restore_lab.backup(database, reference, backup)
            backup_time = time.monotonic()
            _add(database, fixture, 'synthetic_loss_operation_02', 'synthetic_loss_workflow_02', 1)
            if cart_lifecycle.reconcile(database, 1, 'synthetic_loss_operation_02')['status'] != 'COMMITTED':
                raise restore_lab.RecoveryBlocked('Synthetic second operation not committed')
            # Capture bounded identities and fingerprints, not prompts or credentials.
            with restore_lab.admission(database, reference) as db:
                rows = db.execute('SELECT user_id,operation_id,request_hash,result_version FROM cart_operations_v1 ORDER BY operation_id').fetchall()
            captured = {'version': 1, 'deployment': enrolled['deployment'], 'database': enrolled['database'],
                        'epoch': enrolled['epoch'], 'cart_operations': rows,
                        'synthetic_provider_attempt': 'UNKNOWN'}
            # Durable local file then reference binding: neither write is atomic
            # with the preceding primary transaction, and storage is same-host.
            restore_lab._write(evidence, captured)
            with restore_lab._lock(reference, True) as ref:
                record = restore_lab._read(ref)
                record['lab_backup_sha256'] = backup_digest
                record['lab_evidence_sha256'] = restore_lab._hash(evidence)
                restore_lab._write(ref, record)
            if any(Path(str(database) + ext).exists() for ext in ('-wal', '-shm', '-journal')):
                raise restore_lab.RecoveryBlocked('Unexpected disposable sidecars')
            loss_time = time.monotonic()
            database.unlink()  # This file was created by this function only.
            if database.exists():
                raise restore_lab.RecoveryBlocked('Simulated loss failed')
            if damage:
                with open(backup if damage == 'backup' else evidence, 'ab') as target:
                    target.write(b'synthetic corruption')
                    target.flush(); os.fsync(target.fileno())
            # Fence first, even when the following evidence validation fails.
            with restore_lab._lock(reference, True) as ref:
                record = restore_lab._read(ref)
                if record['state'] != 'READY':
                    raise restore_lab.RecoveryBlocked('Recovery already pending')
                old_epoch = record['epoch']
                record.update(state='RESTORE_PREPARED', epoch=old_epoch + 1, backup_sha256=record['lab_backup_sha256'])
                restore_lab._write(ref, record)
                if (restore_lab._hash(backup) != record.get('lab_backup_sha256')
                        or restore_lab._hash(evidence) != record.get('lab_evidence_sha256')):
                    return {'primary_removed': True, 'restored_state': record['state'],
                            'admission_blocked': True, 'integrity_rejected': True,
                            'database_restored': False}
                with closing(restore_lab._connect(backup)) as saved:
                    if saved.execute('PRAGMA integrity_check').fetchone() != ('ok',) or restore_lab._metadata(saved) != (record['deployment'], record['database'], old_epoch):
                        raise restore_lab.RecoveryBlocked('Backup identity or integrity failed')
                captured = json.loads(evidence.read_text())
                if (captured.get('deployment'), captured.get('database'), captured.get('epoch')) != (record['deployment'], record['database'], old_epoch):
                    raise restore_lab.RecoveryBlocked('Evidence identity mismatch')
            restored = restore_lab.resume(database, reference, backup)
            with closing(sqlite3.connect(database)) as db:
                restored_ops = {tuple(row) for row in db.execute('SELECT user_id,operation_id,request_hash,result_version FROM cart_operations_v1')}
                consumed = db.execute('SELECT consumed FROM confirmations WHERE token_hash=?', (confirmation_hash,)).fetchone()
                restored_epoch = restore_lab._metadata(db)[2]
                restored_count = db.execute('SELECT COALESCE(SUM(quantity),0) FROM cart_items').fetchone()[0]
            captured_ops = {tuple(row) for row in captured['cart_operations']}
            missing = captured_ops - restored_ops
            try:
                with restore_lab.admission(database, reference):
                    blocked = False
            except restore_lab.RecoveryBlocked:
                blocked = True
            elapsed = time.monotonic() - loss_time
            return {'primary_removed': True, 'backup_integrity_verified': True,
                    'restored_state': restored['state'], 'restored_epoch': restored_epoch,
                    'previous_epoch': enrolled['epoch'], 'admission_blocked': blocked,
                    'old_approval_invalidated': consumed == (1,),
                    'captured_committed_operations': len(captured_ops),
                    'restored_committed_operations': len(restored_ops),
                    'missing_captured_commits': len(missing),
                    'missing_operation_status': 'COMMITTED_EVIDENCE_RECONSTRUCTION_UNSUPPORTED' if missing else 'NONE',
                    'restored_cart_quantity': restored_count,
                    'synthetic_provider_attempt': captured['synthetic_provider_attempt'],
                    'observed_backup_age_at_loss_seconds': loss_time - backup_time,
                    'observed_loss_to_fenced_restore_seconds': elapsed,
                    'independent_storage_scope': 'same host and filesystem; separate directory',
                    'capture_gap': 'primary commit may precede durable evidence',
                    'automatic_reconstruction': False}
    finally:
        if previous is None:os.environ.pop('TWIGGY_RECOVERY_REFERENCE', None)
        else:os.environ['TWIGGY_RECOVERY_REFERENCE'] = previous
