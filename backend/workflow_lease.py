"""SQLite worker leases for existing provider workflows, not external exactly-once execution.

The cart-add slice checks the bound fence inside the same write transaction as
its effect. Operations already committed remain recoverable after lease loss.
"""
from contextlib import closing
from hashlib import sha256
import time
from backend import recovery_admission


class LeaseConflict(Exception):
    pass


def _digest(worker):
    if not isinstance(worker,str) or not 16 <= len(worker) <= 100:
        raise LeaseConflict('Invalid worker identity')
    return sha256(worker.encode()).hexdigest()


def acquire(path,workflow,owner,session,binding,worker,seconds=30):
    if type(seconds) is not int or not 1 <= seconds <= 120:
        raise LeaseConflict('Invalid lease duration')
    digest=_digest(worker)
    with closing(recovery_admission.connect(path,mode='rw')) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=binding:raise LeaseConflict('Recovery generation changed')
            record=db.execute('SELECT state,deadline,recovery_epoch FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=? AND session_digest=?',
                              (workflow,owner,sha256(session.encode()).hexdigest())).fetchone()
            now=time.time()
            if not record or record[0]!='ACTIVE' or record[1]<=now:raise LeaseConflict('Workflow unavailable')
            if record[2]!=(binding.get('epoch') if binding else None):raise LeaseConflict('Workflow recovery generation changed')
            if db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(workflow,)).fetchone():
                raise LeaseConflict('Cancellation requested')
            old=db.execute('SELECT worker_digest,fence,expires_at,released FROM workflow_leases_v1 WHERE workflow_id=?',(workflow,)).fetchone()
            if old and not old[3] and old[2]>now:raise LeaseConflict('Workflow already leased')
            fence=old[1]+1 if old else 1
            db.execute('INSERT INTO workflow_leases_v1 VALUES(?,?,?,?,?,0) ON CONFLICT(workflow_id) DO UPDATE SET owner_id=excluded.owner_id,worker_digest=excluded.worker_digest,fence=excluded.fence,expires_at=excluded.expires_at,released=0',
                       (workflow,owner,digest,fence,min(now+seconds,record[1])))
            db.commit();return fence
        except BaseException:db.rollback();raise


def assert_current(db,workflow,owner,worker_digest,fence,*,allow_cancel=False):
    from backend.recovery_admission import require_admitted
    binding=require_admitted(db)
    now=time.time()
    row=db.execute('''SELECT l.expires_at,l.released,w.deadline,w.state,w.recovery_epoch
      FROM workflow_leases_v1 l JOIN provider_workflows_v1 w ON w.workflow_id=l.workflow_id
      WHERE l.workflow_id=? AND l.owner_id=? AND l.worker_digest=? AND l.fence=? AND w.owner_id=?''',
      (workflow,owner,worker_digest,fence,owner)).fetchone()
    if not row or row[1] or row[0]<=now or row[2]<=now or row[3]!='ACTIVE':raise LeaseConflict('Lease unavailable or stale')
    if row[4]!=(binding.get('epoch') if binding else None):raise LeaseConflict('Workflow recovery generation changed')
    if not allow_cancel and db.execute('SELECT 1 FROM provider_workflow_controls_v1 WHERE workflow_id=?',(workflow,)).fetchone():raise LeaseConflict('Cancellation requested')


def renew(path,workflow,owner,binding,worker,fence,seconds=30):
    if type(seconds) is not int or not 1<=seconds<=120:raise LeaseConflict('Invalid lease duration')
    with closing(recovery_admission.connect(path,mode='rw')) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=binding:raise LeaseConflict('Recovery generation changed')
            digest=_digest(worker);assert_current(db,workflow,owner,digest,fence)
            deadline=db.execute('SELECT deadline FROM provider_workflows_v1 WHERE workflow_id=?',(workflow,)).fetchone()[0]
            db.execute('UPDATE workflow_leases_v1 SET expires_at=? WHERE workflow_id=?',(min(time.time()+seconds,deadline),workflow))
            db.commit()
        except BaseException:db.rollback();raise


def release(path,workflow,owner,binding,worker,fence):
    with closing(recovery_admission.connect(path,mode='rw')) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if getattr(db,'recovery_binding',None)!=binding:raise LeaseConflict('Recovery generation changed')
            assert_current(db,workflow,owner,_digest(worker),fence,allow_cancel=True)
            changed=db.execute('UPDATE workflow_leases_v1 SET released=1 WHERE workflow_id=? AND owner_id=? AND worker_digest=? AND fence=? AND released=0 AND expires_at>?',
                               (workflow,owner,_digest(worker),fence,time.time())).rowcount
            if changed!=1:raise LeaseConflict('Lease unavailable or stale')
            db.commit()
        except BaseException:db.rollback();raise
