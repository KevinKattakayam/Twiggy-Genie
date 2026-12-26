"""Opt-in order lifecycle evidence export, with a fail-closed local outbox.

A destination label is an operator declaration, not proof of an independent
failure domain. Primary commit and export are separate writes: a lost primary
can therefore leave committed events with no evidence at the destination.
Evidence is an unsigned integrity-checked reference, not an order backup.
"""
from contextlib import closing
import hashlib
import json
import os
import re
import secrets
import stat
import time

from backend.dev_api import connect


class EvidenceError(Exception):
    pass


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _directory(path, expected=None):
    if not isinstance(path, str) or not os.path.isabs(path) or os.path.normpath(path) != path:
        raise EvidenceError('Evidence destination must be a normalized absolute directory.')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.split('/')[1:]:
            if not part:
                continue
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise EvidenceError('Evidence directory must be owned by the worker and have mode 0700.')
        if expected is not None and (info.st_dev, info.st_ino) != expected:
            raise EvidenceError('Evidence directory identity changed.')
        return fd, info
    except BaseException:
        os.close(fd)
        raise


def configure(path, directory, declared_domain):
    """Enable once, through a trusted local operator; no implicit disable."""
    from backend.order_lifecycle_outbox import _binding
    if not isinstance(declared_domain, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', declared_domain):
        raise EvidenceError('Invalid declared failure-domain label.')
    fd, info = _directory(directory)
    os.close(fd)
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        binding = _binding(db)
        row = db.execute('SELECT directory,declared_domain,directory_device,directory_inode,recovery_binding,prior_completed FROM order_evidence_policy_v1 WHERE singleton=1').fetchone()
        if row:
            if tuple(row[:5]) != (directory, declared_domain, info.st_dev, info.st_ino, binding):
                raise EvidenceError('Evidence policy already exists and cannot be replaced here.')
            return {'status': 'ALREADY_ENABLED', 'prior_completed': row[5]}
        prior = db.execute("SELECT count(*) FROM order_lifecycle_outbox_v1 WHERE state='DONE'").fetchone()[0]
        db.execute('INSERT INTO order_evidence_policy_v1 VALUES(1,?,?,?,?,?,?,?,?)',
                   (secrets.token_hex(16), directory, declared_domain, info.st_dev, info.st_ino, binding, time.time(), prior))
        return {'status': 'ENABLED', 'prior_completed': prior}


def _policy(db):
    return db.execute('SELECT stream_id,directory,declared_domain,directory_device,directory_inode,recovery_binding FROM order_evidence_policy_v1 WHERE singleton=1').fetchone()


def _expected(db, event, policy):
    from backend.order_lifecycle_outbox import _binding
    if _binding(db) != policy[5]:
        raise EvidenceError('Recovery binding changed; evidence requires operator reconciliation.')
    row = db.execute('SELECT event_id,order_id,sequence,kind,schema_version,created_at FROM order_lifecycle_outbox_v1 WHERE event_id=?', (event,)).fetchone()
    if not row or not re.fullmatch(r'[0-9a-f]{32}', row[0]):
        raise EvidenceError('Invalid evidence event.')
    body = {'schema_version': 1, 'stream_id': policy[0], 'declared_failure_domain': policy[2],
            'recovery_binding': json.loads(policy[5]),
            'event': dict(zip(('event_id','order_id','sequence','kind','schema_version','created_at'), row))}
    digest = hashlib.sha256(_json(body)).hexdigest()
    return _json({'body': body, 'sha256': digest, 'authenticity': 'UNSIGNED'}) + b'\n', digest


def _read(fd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 16384:
            raise EvidenceError('Invalid evidence file.')
        data = b''
        while len(data) <= 16384:
            chunk = os.read(handle, 16385-len(data))
            if not chunk:
                break
            data += chunk
        return data
    finally:
        os.close(handle)


def _write(policy, event, payload):
    fd, _ = _directory(policy[1], (policy[3], policy[4]))
    name = event + '.json'
    temp = '.tmp-' + secrets.token_hex(16)
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(handle, view):]
            os.fsync(handle)
        finally:
            os.close(handle)
        try:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            if _read(fd, name) != payload:
                raise EvidenceError('Conflicting destination evidence.')
        os.unlink(temp, dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def export_claimed(path, event, worker, fence, *, now=None):
    """Export one claimed committed event, then persist a fenced acknowledgement."""
    from backend.order_lifecycle_outbox import _authorized
    logical_now = now
    now = time.time() if now is None else now
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _authorized(db,event,worker,fence,now)
        policy = _policy(db)
        if not policy:
            return {'status':'DISABLED'}
        payload, digest = _expected(db,event,policy)
    reference=os.environ.get('TWIGGY_RECOVERY_REFERENCE')
    from backend import evidence_auth_v14
    # Hold recovery authority while checking directory separation and writing
    # the base evidence. No evidence bytes are published on an overlap.
    with evidence_auth_v14.publication_guard(reference,policy):
        _write(policy,event,payload)
    # When an operator has enabled evidence authentication, publish and anchor
    # a signature before this worker may acknowledge the committed event. This
    # is a separate durable write; it does not make primary and destination atomic.
    key_directory=os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')
    if reference:
        from backend import evidence_auth_v14,restore_lab
        with restore_lab._lock(reference,True) as ref:
            record=restore_lab._read(ref);auth=record.get('cart_evidence_auth_v1')
            if auth is not None:
                binding=json.loads(policy[5])
                if (not isinstance(binding,dict) or record['state']!='READY' or
                    (record['deployment'],record['database'],record['epoch'])!=
                    (binding.get('deployment'),binding.get('database'),binding.get('epoch'))):
                    raise EvidenceError('Order evidence recovery authority changed.')
                evidence_auth_v14.sign_order_locked(record,auth,policy,event,digest,json.loads(payload))
                restore_lab._write(ref,record)
            elif key_directory:
                raise EvidenceError('Evidence authentication policy unavailable.')
    elif key_directory:
        raise EvidenceError('Evidence authentication reference unavailable.')
    # Use current time for the second fence check, unless tests explicitly
    # supplied a logical clock. File publication never authorizes commerce.
    checked = time.time() if logical_now is None else logical_now
    with closing(connect(path, mode='rw')) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _authorized(db,event,worker,fence,checked)
        if _policy(db) != policy or _expected(db,event,policy) != (payload,digest):
            raise EvidenceError('Evidence authority changed during export.')
        old = db.execute('SELECT stream_id,payload_sha256 FROM order_evidence_export_acks_v1 WHERE event_id=?',(event,)).fetchone()
        if old and tuple(old) != (policy[0],digest):
            raise EvidenceError('Conflicting export acknowledgement.')
        if not old:
            db.execute('INSERT INTO order_evidence_export_acks_v1 VALUES(?,?,?,?)',(event,policy[0],digest,checked))
    return {'status':'EXPORTED'}


def verify_for_ack(db,event):
    policy = _policy(db)
    if not policy:
        return
    payload,digest = _expected(db,event,policy)
    ack = db.execute('SELECT stream_id,payload_sha256 FROM order_evidence_export_acks_v1 WHERE event_id=?',(event,)).fetchone()
    if not ack or tuple(ack) != (policy[0],digest):
        raise EvidenceError('Required export acknowledgement is missing.')
    fd, _ = _directory(policy[1], (policy[3],policy[4]))
    try:
        if _read(fd,event+'.json') != payload:
            raise EvidenceError('Destination evidence differs from the committed event.')
    finally:
        os.close(fd)
    reference=os.environ.get('TWIGGY_RECOVERY_REFERENCE')
    key_directory=os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')
    if reference:
        from backend import evidence_auth_v14,restore_lab
        with restore_lab._lock(reference,False) as ref:
            record=restore_lab._read(ref);auth=record.get('cart_evidence_auth_v1')
            if auth is not None:
                evidence_auth_v14.verify_order_locked(record,policy,event,digest,json.loads(payload),key_directory,required=True)
            elif key_directory:
                raise EvidenceError('Evidence authentication policy unavailable.')
    elif key_directory:
        raise EvidenceError('Evidence authentication reference unavailable.')
