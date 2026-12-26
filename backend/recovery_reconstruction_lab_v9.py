"""Disposable, fenced reconstruction of one synthetic identified cart addition.

This is a laboratory, not a production recovery procedure. It creates its own
database and never accepts a caller-supplied path. Evidence is a same-host,
same-filesystem capture made after the primary commit, not an independently
atomic journal. The capture gap can hide operations. No external effects or
arbitrary requests are replayed, and admission remains blocked after the test.
"""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from backend import cart_lifecycle, commerce, independent_recovery_lab_v8 as old_lab, restore_lab
from backend.dev_api import connect, initialize

TARGETS=('cart_items','cart_settings','cart_operations_v1','cart_dispatch_v1',
         'cart_dispatch_recovery_v1','cart_outbox_v1')
EXCLUDED={'restore_lab_identity','confirmations',*TARGETS}
OP='synthetic_reconstruct_operation_02'
WORKFLOW='synthetic_reconstruct_workflow_02'
UNKNOWN_OP='synthetic_reconstruct_operation_03'


def _json(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False)


def _table(db,name):
    # Names are fixed constants or SQLite-owned schema names, never caller SQL.
    escaped=name.replace('"','""')
    rows=[list(row) for row in db.execute('SELECT * FROM "'+escaped+'"')]
    return sorted(rows,key=_json)


def _state(db):
    return {name:_table(db,name) for name in TARGETS}


def _unaffected(db):
    names=[row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    data={name:_table(db,name) for name in names if name not in EXCLUDED}
    return sha256(_json(data).encode()).hexdigest()


def _replace(rows,before,after):
    rows.remove(before);rows.append(after);rows.sort(key=_json)


def _expected(before,after,binding):
    """Derive allowed change independently; reject unrelated captured edits."""
    expected=deepcopy(before)
    _replace(expected['cart_items'],[1,'d4',1],[1,'d4',2])
    settings=next(row for row in expected['cart_settings'] if row[0]==1)
    if settings[1]!=1:raise restore_lab.RecoveryBlocked('Unexpected cart revision')
    changed=settings.copy();changed[1]=2;_replace(expected['cart_settings'],settings,changed)
    digest=cart_lifecycle.fingerprint(WORKFLOW,'d4',1,1)
    tables=('cart_operations_v1','cart_dispatch_v1','cart_dispatch_recovery_v1','cart_outbox_v1')
    added={}
    for table in tables:
        delta=[row for row in after[table] if row not in before[table]]
        if len(delta)!=1:raise restore_lab.RecoveryBlocked('Evidence is incomplete or ambiguous')
        added[table]=delta[0]
    op=added['cart_operations_v1'];dispatch=added['cart_dispatch_v1']
    recovery=added['cart_dispatch_recovery_v1'];outbox=added['cart_outbox_v1']
    if (len(op)!=6 or op[:5]!=[1,OP,WORKFLOW,digest,2] or type(op[5]) is not int
        or len(dispatch)!=8 or dispatch[:6]!=[1,OP,WORKFLOW,digest,1,'COMMITTED']
        or type(dispatch[6]) is not int or type(dispatch[7]) is not int
        or recovery!=[1,OP,_json(binding)]):
        raise restore_lab.RecoveryBlocked('Operation fingerprint or journal evidence differs')
    event=sha256(('cart-add-v1:1:'+OP).encode()).hexdigest()
    if (len(outbox)!=10 or outbox[:4]!=[event,1,OP,2] or type(outbox[4]) is not int
        or outbox[5:]!=['PENDING',0,None,None,None]):
        raise restore_lab.RecoveryBlocked('Local outbox evidence is not safely reconstructable')
    for table in tables:expected[table].append(added[table]);expected[table].sort(key=_json)
    if expected!=after:raise restore_lab.RecoveryBlocked('Captured post-state contains unrelated changes')
    return expected


def _reconstruct(database,reference,evidence):
    """Apply one validated evidence-derived state transition while fenced."""
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref)
        if record['state']!='RECONCILIATION_REQUIRED' or restore_lab._hash(evidence)!=record.get('lab_evidence_sha256'):
            raise restore_lab.RecoveryBlocked('Recovery evidence unavailable')
        data=json.loads(evidence.read_text())
        binding={'deployment':record['deployment'],'database':record['database'],'epoch':record['epoch']-1}
        if (data.get('version')!=1 or data.get('binding')!=binding
            or data.get('operation')!=OP or data.get('unresolved')!=[UNKNOWN_OP]):
            raise restore_lab.RecoveryBlocked('Recovery identity or incomplete evidence changed')
        try:expected=_expected(data['before'],data['after'],binding)
        except (KeyError,ValueError,TypeError,StopIteration):raise restore_lab.RecoveryBlocked('Evidence invalid') from None
        with closing(restore_lab._connect(database)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if (restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch'])
                or db.execute('PRAGMA integrity_check').fetchone()!=('ok',)
                or _unaffected(db)!=data.get('unaffected_sha256')
                or _table(db,'confirmations')!=data.get('fenced_confirmations')):
                raise restore_lab.RecoveryBlocked('Restore identity or unaffected state differs')
            current=_state(db)
            if current==expected:
                return {'status':'ALREADY_RECONSTRUCTED','unresolved':1}
            if current!=data['before']:raise restore_lab.RecoveryBlocked('Restored pre-state differs')
            db.execute('UPDATE cart_items SET quantity=2 WHERE user_id=1 AND dish_id=? AND quantity=1',('d4',))
            if db.execute('UPDATE cart_settings SET version=2 WHERE user_id=1 AND version=1').rowcount!=1:
                raise restore_lab.RecoveryBlocked('Restored cart changed')
            for table in ('cart_operations_v1','cart_dispatch_v1','cart_dispatch_recovery_v1','cart_outbox_v1'):
                item=next(row for row in expected[table] if row not in current[table])
                db.execute('INSERT INTO '+table+' VALUES('+','.join('?' for _ in item)+')',item)
            # Verify directly from persisted transactional state before commit;
            # no request dispatch or model/tool execution is performed.
            if (_state(db)!=expected or _unaffected(db)!=data['unaffected_sha256']
                or _table(db,'confirmations')!=data['fenced_confirmations']):
                raise restore_lab.RecoveryBlocked('Post-reconstruction verification failed')
        # A second connection independently checks the committed local state.
        with closing(restore_lab._connect(database)) as checked:
            if (_state(checked)!=expected or _unaffected(checked)!=data['unaffected_sha256']
                or _table(checked,'confirmations')!=data['fenced_confirmations']
                or checked.execute('PRAGMA integrity_check').fetchone()!=('ok',)):
                raise restore_lab.RecoveryBlocked('Committed reconstruction verification failed')
        return {'status':'RECONSTRUCTED','unresolved':1}


def run(*,fault=None):
    """Run only on new disposable /tmp state; call from a dedicated process."""
    if fault not in (None,'evidence','fingerprint','prestate','poststate','unaffected','epoch','incomplete'):
        raise ValueError('Unsupported synthetic fault')
    previous=os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
    try:
        with tempfile.TemporaryDirectory(prefix='twiggy-reconstruction-v9-',dir='/tmp') as folder:
            root=Path(folder);primary=root/'primary';independent=root/'evidence'
            primary.mkdir(mode=0o700);independent.mkdir(mode=0o700)
            database=primary/'primary.sqlite';reference=independent/'reference.json'
            backup=independent/'backup.sqlite';evidence=independent/'evidence.json'
            fixture=json.loads(old_lab.FIXTURE.read_text())['restaurants']
            initialize(database)
            with closing(connect(database)) as db,db:
                db.execute('CREATE TABLE cart_items(user_id INTEGER NOT NULL,dish_id TEXT NOT NULL,quantity INTEGER NOT NULL,PRIMARY KEY(user_id,dish_id))')
                db.execute("INSERT INTO users(id,diet,allergens,city,budget) VALUES(1,'veg','[]','Pune',1000)")
            commerce.setup(database,fixture);enrolled=restore_lab.initialize(database,reference)
            os.environ['TWIGGY_RECOVERY_REFERENCE']=str(reference)
            old_lab._add(database,fixture,'synthetic_reconstruct_operation_01','synthetic_reconstruct_workflow_01',0)
            cart_lifecycle.reconcile(database,1,'synthetic_reconstruct_operation_01')
            confirmation=commerce.preview(database,1,fixture)['confirmation_id'];confirmation_hash=sha256(confirmation.encode()).hexdigest()
            backup_hash=restore_lab.backup(database,reference,backup);backup_at=time.monotonic()
            with restore_lab.admission(database,reference) as db:
                db.execute('BEGIN');before=_state(db);unaffected=_unaffected(db)
                fenced_confirmations=_table(db,'confirmations')
                for row in fenced_confirmations:row[4]=1
            old_lab._add(database,fixture,OP,WORKFLOW,1);cart_lifecycle.reconcile(database,1,OP)
            with restore_lab.admission(database,reference) as db:
                db.execute('BEGIN');after=_state(db)
                if _unaffected(db)!=unaffected:raise restore_lab.RecoveryBlocked('Unrelated state changed')
            binding={'deployment':enrolled['deployment'],'database':enrolled['database'],'epoch':enrolled['epoch']}
            _expected(before,after,binding)
            # A later committed operation is deliberately represented only by
            # identity: it cannot safely be reconstructed from this evidence.
            old_lab._add(database,fixture,UNKNOWN_OP,'synthetic_reconstruct_workflow_03',2)
            cart_lifecycle.reconcile(database,1,UNKNOWN_OP)
            captured={'version':1,'binding':binding,'operation':OP,'before':before,'after':after,
                      'unaffected_sha256':unaffected,'fenced_confirmations':fenced_confirmations,'unresolved':[UNKNOWN_OP]}
            if fault=='fingerprint':
                next(row for row in captured['after']['cart_operations_v1'] if row[1]==OP)[3]='0'*64
            if fault=='poststate':
                next(row for row in captured['after']['cart_items'] if row[:2]==[1,'d4'])[2]=3
            if fault=='incomplete':del captured['after']
            restore_lab._write(evidence,captured)
            with restore_lab._lock(reference,True) as ref:
                record=restore_lab._read(ref);record['lab_evidence_sha256']=restore_lab._hash(evidence);restore_lab._write(ref,record)
            if fault=='evidence':
                with evidence.open('ab') as stream:stream.write(b'synthetic-corruption');stream.flush();os.fsync(stream.fileno())
            if any(Path(str(database)+ext).exists() for ext in ('-wal','-shm','-journal')):
                raise restore_lab.RecoveryBlocked('Unexpected disposable sidecars')
            loss_at=time.monotonic();database.unlink()
            with restore_lab._lock(reference,True) as ref:
                record=restore_lab._read(ref)
                if record['state']!='READY' or restore_lab._hash(backup)!=backup_hash:raise restore_lab.RecoveryBlocked('Backup identity mismatch')
                record.update(state='RESTORE_PREPARED',epoch=record['epoch']+1,backup_sha256=backup_hash);restore_lab._write(ref,record)
            restore_lab.resume(database,reference,backup)
            if fault in ('prestate','unaffected','epoch'):
                with closing(sqlite3.connect(database)) as db,db:
                    if fault=='prestate':db.execute("UPDATE cart_items SET quantity=9 WHERE user_id=1 AND dish_id='d4'")
                    elif fault=='unaffected':db.execute('UPDATE users SET budget=1 WHERE id=1')
                    else:db.execute('UPDATE restore_lab_identity SET epoch=epoch+1 WHERE id=1')
            try:
                outcome=_reconstruct(database,reference,evidence)
                repeated=_reconstruct(database,reference,evidence)
                rejected=False
            except restore_lab.RecoveryBlocked:
                outcome={'status':'REJECTED'};repeated=None;rejected=True
            with closing(sqlite3.connect(database)) as db:
                quantity=db.execute('SELECT quantity FROM cart_items WHERE user_id=1 AND dish_id=?',('d4',)).fetchone()[0]
                count=db.execute('SELECT count(*) FROM cart_operations_v1 WHERE operation_id=?',(OP,)).fetchone()[0]
                unknown_count=db.execute('SELECT count(*) FROM cart_operations_v1 WHERE operation_id=?',(UNKNOWN_OP,)).fetchone()[0]
                consumed=db.execute('SELECT consumed FROM confirmations WHERE token_hash=?',(confirmation_hash,)).fetchone()
            try:
                with restore_lab.admission(database,reference):blocked=False
            except restore_lab.RecoveryBlocked:blocked=True
            return {'reconstruction':outcome['status'],'repeat':repeated['status'] if repeated else None,
                    'fault_rejected':rejected,'restored_cart_quantity':quantity,'reconstructed_record_count':count,
                    'incomplete_operation_record_count':unknown_count,'incomplete_operation':'UNRESOLVED',
                    'admission_blocked':blocked,'old_approval_invalidated':consumed==(1,),
                    'backup_age_at_loss_seconds':loss_at-backup_at,
                    'loss_to_fenced_result_seconds':time.monotonic()-loss_at,
                    'evidence_scope':'same host and filesystem; non-atomic after primary commit',
                    'supported_scope':'one synthetic identified version-bound addition; no external effects'}
    finally:
        if previous is None:os.environ.pop('TWIGGY_RECOVERY_REFERENCE',None)
        else:os.environ['TWIGGY_RECOVERY_REFERENCE']=previous
