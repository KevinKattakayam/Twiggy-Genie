"""Durable, conservative provider-attempt accounting for a single SQLite database.

A dispatch reservation is committed before network I/O. A process death in that
window is indistinguishable from a dispatched request and is never replayed by
this module. This is not a durable conversation or independent recovery journal.
"""
from contextlib import closing
import hashlib
import os
import re
import secrets
import time

from backend import recovery_admission

class AdmissionError(Exception):
    pass


def _connect(path):
    db = recovery_admission.connect(path, mode='rw')
    db.execute('PRAGMA busy_timeout = 10000')
    return db


def _schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS provider_workflows_v1 (
        workflow_id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL,
        session_digest TEXT NOT NULL, recovery_epoch INTEGER,
        state TEXT NOT NULL CHECK(state IN ('ACTIVE','FINISHED','INTERRUPTED')),
        revision INTEGER NOT NULL DEFAULT 0, deadline REAL NOT NULL,
        attempt_limit INTEGER NOT NULL, token_limit INTEGER, created REAL NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS provider_attempts_v1 (
        attempt_id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL REFERENCES provider_workflows_v1(workflow_id),
        provider TEXT NOT NULL, model TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('DISPATCH_POSSIBLE','RESPONSE_RECEIVED','REPORTED','USAGE_UNKNOWN')),
        estimated_input INTEGER NOT NULL, reserved_output INTEGER NOT NULL,
        reported_input INTEGER, reported_output INTEGER, created REAL NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS provider_workflows_owner_v1 ON provider_workflows_v1(owner_id,created DESC)')
    db.execute('CREATE INDEX IF NOT EXISTS provider_attempts_workflow_v1 ON provider_attempts_v1(workflow_id,created DESC)')
    db.execute('''CREATE TABLE IF NOT EXISTS provider_workflow_controls_v1 (
        workflow_id TEXT PRIMARY KEY REFERENCES provider_workflows_v1(workflow_id),
        cancelled_at REAL NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS provider_tool_admissions_v1 (
        invocation_id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL REFERENCES provider_workflows_v1(workflow_id),
        tool TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('ADMITTED','OBSERVED')),
        result_status TEXT, created REAL NOT NULL)''')


def create(path, workflow_id, owner_id, session_id, recovery_binding, deadline, attempts, token_limit):
    if type(owner_id) is not int or owner_id < 1 or not isinstance(session_id, str) or not session_id:
        raise AdmissionError('Invalid workflow ownership')
    digest=hashlib.sha256(session_id.encode()).hexdigest()
    epoch=recovery_binding.get('epoch') if recovery_binding else None
    with closing(_connect(path)) as db:
        _schema(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=recovery_binding:
                raise AdmissionError('Recovery generation changed')
            # Persist optional policies before any network-attempt reservation.
            for provider in ('groq','openai'):_shared_policy(db,provider)
            db.execute('INSERT INTO provider_workflows_v1 VALUES (?,?,?,?,?,0,?,?,?,?)',
                       (workflow_id,owner_id,digest,epoch,'ACTIVE',deadline,attempts,token_limit,time.time()))
            db.commit()
        except BaseException:
            db.rollback();raise


def _check_lease(db, workflow_id, owner_id, lease, *, allow_cancel=False):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_leases_v1'").fetchone():
        if lease is not None:raise AdmissionError('Workflow lease migration unavailable')
        return
    exists=db.execute('SELECT 1 FROM workflow_leases_v1 WHERE workflow_id=?',(workflow_id,)).fetchone()
    if lease is not None and not exists:raise AdmissionError('Workflow lease unavailable')
    if exists:
        if not isinstance(lease,tuple) or len(lease)!=2:raise AdmissionError('Workflow lease required')
        from backend import workflow_lease
        try:workflow_lease.assert_current(db,workflow_id,owner_id,*lease,allow_cancel=allow_cancel)
        except workflow_lease.LeaseConflict as error:raise AdmissionError(str(error)) from None


def _shared_policy(db,provider):
    raw=os.environ.get('TWIGGY_'+provider.upper()+'_SHARED_TOKEN_LIMIT')
    configured=None
    if raw is not None:
        if not raw.isascii() or not raw.isdecimal() or len(raw)>10 or not 1<=int(raw)<=1_000_000_000:
            raise AdmissionError('Invalid shared provider budget')
        configured=int(raw)
    exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_shared_budgets_v1'").fetchone()
    if not exists:
        if configured is not None:raise AdmissionError('Shared provider budget migration unavailable')
        return None
    row=db.execute('SELECT token_limit FROM provider_shared_budgets_v1 WHERE provider=?',(provider,)).fetchone()
    if row is None and configured is not None:
        db.execute('INSERT INTO provider_shared_budgets_v1 VALUES(?,?,?)',(provider,configured,time.time()))
        row=(configured,)
    if row is None:return None
    if configured is not None and configured!=row[0]:raise AdmissionError('Shared provider budget configuration differs')
    return row[0]


def _shared_admission(db,provider,estimated_input,reserved_output):
    """Enforce a persistent provider-wide estimate under the write lock.

    A stored policy survives environment removal; conflicting settings fail
    closed. Unknown reported usage quarantines subsequent shared admissions.
    The heuristic is not a tokenizer or an external billing cap.
    """
    limit=_shared_policy(db,provider)
    if limit is None:return
    rows=db.execute('SELECT state,estimated_input,reserved_output,reported_input,reported_output FROM provider_attempts_v1 WHERE provider=?',(provider,)).fetchall()
    consumed=0
    for state,estimate,reserved,reported_in,reported_out in rows:
        if state=='USAGE_UNKNOWN':raise AdmissionError('Shared provider usage is unknown')
        if state=='REPORTED':
            if type(reported_in) is not int or type(reported_out) is not int or min(reported_in,reported_out)<0:
                raise AdmissionError('Shared provider usage is unknown')
            consumed+=reported_in+reported_out
        elif state in ('DISPATCH_POSSIBLE','RESPONSE_RECEIVED'):
            consumed+=estimate+reserved
        else:raise AdmissionError('Shared provider usage is unknown')
    if consumed+estimated_input+reserved_output>limit:raise AdmissionError('Shared provider estimate budget exhausted')


def reserve(path, workflow_id, owner_id, session_id, recovery_binding, provider, model, estimated_input, reserved_output, *, lease=None):
    if provider not in ('groq','openai') or not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9._:/-]{1,100}',model):
        raise AdmissionError('Invalid provider configuration')
    if type(estimated_input) is not int or estimated_input<0 or type(reserved_output) is not int or reserved_output<1:
        raise AdmissionError('Invalid resource reservation')
    with closing(_connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=recovery_binding:raise AdmissionError('Recovery generation changed')
            _check_lease(db,workflow_id,owner_id,lease)
            digest=hashlib.sha256(session_id.encode()).hexdigest()
            row=db.execute('SELECT state,deadline,attempt_limit,token_limit FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?',(workflow_id,owner_id,digest)).fetchone()
            if row is None or row[0]!='ACTIVE' or time.time()>=row[1]:raise AdmissionError('Workflow unavailable or expired')
            if db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(workflow_id,)).fetchone():
                raise AdmissionError('Workflow cancellation requested')
            attempts=db.execute('SELECT state,estimated_input,reserved_output,reported_input,reported_output FROM provider_attempts_v1 WHERE workflow_id=?',(workflow_id,)).fetchall()
            if len(attempts)>=row[2]:raise AdmissionError('Provider attempt budget exhausted')
            if lease is not None and any(a[0]!='REPORTED' for a in attempts):
                raise AdmissionError('Prior provider outcome or usage is unresolved')
            if row[3] is not None:
                if any(a[0]!='REPORTED' for a in attempts):raise AdmissionError('Prior provider usage unknown')
                consumed=sum(a[3]+a[4] for a in attempts)
                if consumed+estimated_input+reserved_output>row[3]:raise AdmissionError('Provider estimate budget exhausted')
            _shared_admission(db,provider,estimated_input,reserved_output)
            attempt_id=secrets.token_urlsafe(18)
            db.execute('INSERT INTO provider_attempts_v1 VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (attempt_id,workflow_id,provider,model,'DISPATCH_POSSIBLE',estimated_input,reserved_output,None,None,time.time()))
            db.execute('UPDATE provider_workflows_v1 SET revision=revision+1 WHERE workflow_id=?',(workflow_id,))
            db.commit();return attempt_id
        except BaseException:
            db.rollback();raise


def cancel(path, workflow_id, owner_id, *, bearer_digest=None):
    """Block future admissions, without claiming to stop already admitted work."""
    with closing(_connect(path)) as db:
        _schema(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            if bearer_digest is not None:
                from backend import transaction_authority
                if not transaction_authority.valid(db,owner_id,bearer_digest):
                    raise AdmissionError('Workflow unavailable')
            row=db.execute('SELECT state FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=?',
                           (workflow_id,owner_id)).fetchone()
            if row is None:raise AdmissionError('Workflow unavailable')
            if row[0]!='ACTIVE':return 'ALREADY_ENDED'
            inserted=db.execute('INSERT OR IGNORE INTO provider_workflow_controls_v1 VALUES(?,?)',
                                (workflow_id,time.time())).rowcount
            if inserted:db.execute('UPDATE provider_workflows_v1 SET revision=revision+1 WHERE workflow_id=?',(workflow_id,))
            db.commit()
            return 'CANCELLATION_REQUESTED'
        except BaseException:
            db.rollback();raise


def admit_tool(path, workflow_id, owner_id, session_id, recovery_binding, name, limit, *, lease=None):
    """Serialize cancellation and tool admission; admission is not a commit."""
    if name not in ('view_cart','search_restaurants','get_menu','add_to_cart','preview_order','place_order','track_order','cancel_order'):
        raise AdmissionError('Unsupported tool')
    with closing(_connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=recovery_binding:raise AdmissionError('Recovery generation changed')
            _check_lease(db,workflow_id,owner_id,lease)
            row=db.execute('SELECT state,deadline FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?',
                           (workflow_id,owner_id,hashlib.sha256(session_id.encode()).hexdigest())).fetchone()
            if not row or row[0]!='ACTIVE' or time.time()>=row[1]:raise AdmissionError('Workflow unavailable or expired')
            if db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(workflow_id,)).fetchone():
                raise AdmissionError('Workflow cancellation requested')
            if lease is not None and db.execute("SELECT 1 FROM provider_tool_admissions_v1 WHERE workflow_id=? AND state='ADMITTED' LIMIT 1",(workflow_id,)).fetchone():
                raise AdmissionError('Prior tool outcome requires reconciliation')
            if db.execute('SELECT count(*) FROM provider_tool_admissions_v1 WHERE workflow_id=?',(workflow_id,)).fetchone()[0]>=limit:
                raise AdmissionError('Workflow tool budget exhausted')
            invocation=secrets.token_urlsafe(18)
            db.execute('INSERT INTO provider_tool_admissions_v1 VALUES(?,?,?,?,?,?)',
                       (invocation,workflow_id,name,'ADMITTED',None,time.time()))
            db.execute('UPDATE provider_workflows_v1 SET revision=revision+1 WHERE workflow_id=?',(workflow_id,))
            db.commit();return invocation
        except BaseException:
            db.rollback();raise


def observe_tool(path,workflow_id,owner_id,session_id,recovery_binding,invocation,status,*,lease=None):
    """Record a bounded observed response, not proof of a committed effect."""
    value=status if status in ('OK','REJECTED','NOT_FOUND','UNKNOWN') else 'OTHER'
    with closing(_connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=recovery_binding:raise AdmissionError('Recovery generation changed')
            _check_lease(db,workflow_id,owner_id,lease,allow_cancel=True)
            changed=db.execute('''UPDATE provider_tool_admissions_v1 SET state='OBSERVED',result_status=?
                WHERE invocation_id=? AND workflow_id=? AND state='ADMITTED' AND EXISTS
                (SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?)''',
                (value,invocation,workflow_id,workflow_id,owner_id,hashlib.sha256(session_id.encode()).hexdigest())).rowcount
            if changed!=1:raise AdmissionError('Stale tool admission')
            db.execute('UPDATE provider_workflows_v1 SET revision=revision+1 WHERE workflow_id=?',(workflow_id,))
            db.commit()
        except BaseException:
            db.rollback();raise


def transition(path, workflow_id, owner_id, session_id, recovery_binding, attempt_id, old, new, usage=None, *, lease=None):
    allowed={('DISPATCH_POSSIBLE','RESPONSE_RECEIVED'),('DISPATCH_POSSIBLE','USAGE_UNKNOWN'),
             ('RESPONSE_RECEIVED','REPORTED'),('RESPONSE_RECEIVED','USAGE_UNKNOWN')}
    if (old,new) not in allowed:raise AdmissionError('Invalid attempt transition')
    if new=='REPORTED' and (not isinstance(usage,tuple) or len(usage)!=2 or any(type(x) is not int or x<0 for x in usage)):
        raise AdmissionError('Invalid provider usage')
    with closing(_connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=recovery_binding:raise AdmissionError('Recovery generation changed')
            _check_lease(db,workflow_id,owner_id,lease,allow_cancel=True)
            values=usage if usage is not None else (None,None)
            cursor=db.execute('''UPDATE provider_attempts_v1 SET state=?,reported_input=?,reported_output=?
              WHERE attempt_id=? AND workflow_id=? AND state=? AND EXISTS
              (SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=? AND state='ACTIVE')''',
              (new,*values,attempt_id,workflow_id,old,workflow_id,owner_id,hashlib.sha256(session_id.encode()).hexdigest()))
            if cursor.rowcount!=1:raise AdmissionError('Stale provider attempt')
            db.execute('UPDATE provider_workflows_v1 SET revision=revision+1 WHERE workflow_id=?',(workflow_id,))
            db.commit()
        except BaseException:
            db.rollback();raise


def finish(path,workflow_id,owner_id,session_id,recovery_binding,*,lease=None):
    with closing(_connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=recovery_binding:raise AdmissionError('Recovery generation changed')
            _check_lease(db,workflow_id,owner_id,lease,allow_cancel=True)
            unresolved=db.execute("SELECT 1 FROM provider_attempts_v1 WHERE workflow_id=? AND state!='REPORTED' LIMIT 1",(workflow_id,)).fetchone()
            unresolved = unresolved or db.execute("""SELECT 1 FROM provider_tool_admissions_v1 WHERE workflow_id=? AND
                (state='ADMITTED' OR result_status IN ('UNKNOWN','OTHER') OR
                 (tool NOT IN ('view_cart','search_restaurants','get_menu','track_order') AND result_status!='OK')) LIMIT 1""",(workflow_id,)).fetchone()
            db.execute("UPDATE provider_workflows_v1 SET state=?,revision=revision+1 WHERE workflow_id=? AND owner_id=? AND session_digest=? AND state='ACTIVE'",
                       ('INTERRUPTED' if unresolved else 'FINISHED',workflow_id,owner_id,hashlib.sha256(session_id.encode()).hexdigest()))
            db.commit()
        except BaseException:
            db.rollback();raise


def list_owner(path,owner_id):
    """Inspection only; neither a continuation nor proof of a business outcome."""
    with closing(recovery_admission.connect(path,mode='ro')) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_workflows_v1'").fetchone() is None:return []
        controls=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_workflow_controls_v1'").fetchone()
        cancellation = "EXISTS(SELECT 1 FROM provider_workflow_controls_v1 c WHERE c.workflow_id=w.workflow_id)" if controls else '0'
        rows=db.execute('''SELECT w.workflow_id,w.state,w.revision,w.created,
          (SELECT count(*) FROM provider_attempts_v1 a WHERE a.workflow_id=w.workflow_id),
          (SELECT a.state FROM provider_attempts_v1 a WHERE a.workflow_id=w.workflow_id ORDER BY a.created DESC,a.attempt_id DESC LIMIT 1), '''+cancellation+'''
          FROM provider_workflows_v1 w WHERE w.owner_id=? ORDER BY w.created DESC LIMIT 20''',(owner_id,)).fetchall()
        return [{'workflow_id':row[0],'state':row[1],'revision':row[2],'created':row[3],
                 'attempt_count':row[4],'latest_attempt':row[5],'cancellation_requested':bool(row[6]),
                 'cancellation_status':('NOT_REQUESTED' if not row[6] else
                     'COMPLETED' if row[1]=='FINISHED' else
                     'RECONCILIATION_REQUIRED' if row[1]=='INTERRUPTED' else 'REQUESTED'),
                 'continuation_available':False} for row in rows]


def usage_owner(path,owner_id,workflow_id,bearer):
    """Read this owner's accounting evidence, never release a reservation.

    Estimates are admission estimates, not a provider invoice or billing cap.
    Unknown outcomes remain unknown even if a workflow has ended.
    """
    if (type(owner_id) is not int or owner_id<1 or not isinstance(workflow_id,str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}',workflow_id)
            or not isinstance(bearer,str) or not bearer):
        raise AdmissionError('Workflow unavailable')
    with closing(recovery_admission.connect(path,mode='ro')) as db:
        from backend.approval_workflow_fences import _bearer_current
        db.execute('BEGIN')
        if not _bearer_current(db,owner_id,hashlib.sha256(bearer.encode()).hexdigest()):
            raise AdmissionError('Workflow unavailable')
        if not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=?',(workflow_id,owner_id)).fetchone():
            raise AdmissionError('Workflow unavailable')
        rows=db.execute('''SELECT provider,state,estimated_input,reserved_output,reported_input,reported_output
                           FROM provider_attempts_v1 WHERE workflow_id=? ORDER BY created,attempt_id LIMIT 11''',(workflow_id,)).fetchall()
        attempts=[]
        for provider,state,estimated,reserved,reported_in,reported_out in rows[:10]:
            if (provider not in ('groq','openai') or state not in ('DISPATCH_POSSIBLE','RESPONSE_RECEIVED','REPORTED','USAGE_UNKNOWN')
                    or type(estimated) is not int or estimated<0 or type(reserved) is not int or reserved<1):
                raise AdmissionError('Usage evidence unavailable')
            reported=(type(reported_in) is int and type(reported_out) is int and min(reported_in,reported_out)>=0)
            attempts.append({'provider':provider,'state':state,'estimated_input':estimated,'reserved_output':reserved,
                             'reported_input':reported_in if state=='REPORTED' and reported else None,
                             'reported_output':reported_out if state=='REPORTED' and reported else None,
                             'usage_known':state=='REPORTED' and reported})
        return {'attempts':attempts,'truncated':len(rows)>10,
                'unknown_usage':len(rows)>10 or any(not attempt['usage_known'] for attempt in attempts),
                'estimate_is_billing_limit':False,'automatic_release':False}
