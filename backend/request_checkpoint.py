"""Owner-scoped, revision-bound discovery checkpoints; never commerce authority.

Only references and fingerprints are stored here. Typed requirements remain in
commerce_requests. Recovery creates a fresh read-only search and never resumes a
provider call, pending approval, candidate reference, or uncertain mutation.
"""
from contextlib import closing
import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from backend import catalog_revision, commerce
from backend.dev_api import connect


class Binding(BaseModel):
    """Only bounded metadata, not a serialized prompt or approval."""
    model_config=ConfigDict(extra='forbid',strict=True,allow_inf_nan=False)
    request_revision: int = Field(ge=1)
    checkpoint_revision: int = Field(ge=1)
    state_fingerprint: str = Field(pattern=r'^[0-9a-f]{64}$')
    cart_version: int = Field(ge=0)
    intent_revision: int = Field(ge=0)
    catalog_generation: str = Field(pattern=r'^[0-9a-f]{32}$')
    catalog_revision: int = Field(ge=0)
    recovery_epoch: int | None
    expires_at: float
    workflow_id: str | None = Field(default=None,max_length=100)
    schema_version: Literal[1]


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='request_checkpoints_v1'").fetchone())


def _facts(db,uid):
    # Reading settings may create a row; roll it back so checkpoint inspection
    # never changes the account or cart.
    from backend import proposals
    db.execute('SAVEPOINT checkpoint_read')
    try:
        _,conf,_,_,fingerprint=proposals.current(db,uid)
        catalog=catalog_revision.current(db)
        if catalog is None:raise commerce.Rejected('Catalog revision unavailable.')
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
        intent=db.execute('SELECT revision FROM meal_intents WHERE user_id=?',(uid,)).fetchone() if exists else None
        return fingerprint,conf['version'],intent[0] if intent else 0,catalog
    finally:
        db.execute('ROLLBACK TO checkpoint_read');db.execute('RELEASE checkpoint_read')


def record(db,uid,request_id,request_revision,state,expiry,stamp,*,previous_revision=None):
    """Atomically capture a draft revision in its caller's write transaction."""
    if not available(db):return  # Compatibility for pre-migration standalone users.
    from backend import workflow_context, workflow_lease
    workflow=None;context=workflow_context.CURRENT.get()
    if context is not None and context.owner_id==uid and context.journal_started:
        if context.lease_identity() is None:raise commerce.Rejected('Workflow lease unavailable.')
        try:workflow_lease.assert_current(db,context.workflow_id,uid,*context.lease_identity())
        except workflow_lease.LeaseConflict:raise commerce.Rejected('Workflow lease changed.') from None
        workflow=context.workflow_id
    fingerprint,version,intent,catalog=_facts(db,uid)
    epoch=getattr(db,'recovery_binding',None)
    epoch=epoch.get('epoch') if epoch else None
    stage='AWAITING_CLARIFICATION' if state.get('unresolved') else 'READY'
    if previous_revision is None:
        db.execute('INSERT INTO request_checkpoints_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (request_id,uid,workflow,request_revision,1,stage,fingerprint,version,intent,
                    catalog['generation'],catalog['revision'],epoch,stamp,expiry,1))
    else:
        prior=db.execute('SELECT request_revision FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=?',(request_id,uid)).fetchone()
        if not prior:return  # Existing drafts created before migration are unchanged.
        if prior[0]!=previous_revision:raise commerce.Rejected('Checkpoint changed; review again.')
        changed=db.execute('''UPDATE request_checkpoints_v1 SET request_revision=?,checkpoint_revision=checkpoint_revision+1,
            stage=?,state_fingerprint=?,cart_version=?,intent_revision=?,catalog_generation=?,catalog_revision=?,recovery_epoch=?
            WHERE request_id=? AND owner_id=? AND request_revision=?''',
            (request_revision,stage,fingerprint,version,intent,catalog['generation'],catalog['revision'],epoch,
             request_id,uid,previous_revision)).rowcount
        if changed!=1:raise commerce.Rejected('Checkpoint changed; review again.')


def list_owner(path,uid):
    with closing(connect(path,mode='ro')) as db:
        if not available(db):return []
        rows=db.execute('''SELECT c.request_id,c.checkpoint_revision,c.request_revision,c.stage,c.created_at,c.expires_at
          FROM request_checkpoints_v1 c JOIN commerce_requests r ON r.request_id=c.request_id AND r.user_id=c.owner_id
          WHERE c.owner_id=? AND c.expires_at>? AND r.status='active' ORDER BY c.created_at DESC LIMIT 64''',(uid,time.time())).fetchall()
        return [{'request_id':r[0],'checkpoint_revision':r[1],'request_revision':r[2],
                 'stage':r[3],'created_at':r[4],'expires_at':r[5]} for r in rows]


def authorize_resume(path,uid,request_id,expected_checkpoint_revision):
    """Inspect owner state under a write lock; return no old decision authority."""
    from backend import cart_lifecycle, contract_recovery, request_store
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not available(db):raise commerce.Rejected('Checkpoint unavailable.')
        row=db.execute('''SELECT request_revision,checkpoint_revision,state_fingerprint,cart_version,intent_revision,
                catalog_generation,catalog_revision,recovery_epoch,expires_at,workflow_id,schema_version
                FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=?''',(request_id,uid)).fetchone()
        if not row:
            raise commerce.Rejected('Checkpoint unavailable or changed.')
        try:
            binding=Binding.model_validate(dict(zip(Binding.model_fields,row)))
        except ValidationError:
            raise commerce.Rejected('Checkpoint evidence is invalid.') from None
        if type(expected_checkpoint_revision) is not int or binding.checkpoint_revision!=expected_checkpoint_revision or time.time()>=binding.expires_at:
            raise commerce.Rejected('Checkpoint unavailable or changed.')
        epoch=getattr(db,'recovery_binding',None);epoch=epoch.get('epoch') if epoch else None
        if binding.recovery_epoch!=epoch:raise commerce.Rejected('Recovery generation changed.')
        draft=request_store._load(db,uid,request_id,time.time())
        if draft['revision']!=binding.request_revision:raise commerce.Rejected('Request changed.')
        try:contract_recovery.assert_clear(db,uid)
        except contract_recovery.Pending:raise commerce.Rejected('An earlier order change needs checking.') from None
        if cart_lifecycle.pending(db,uid):raise commerce.Rejected('An earlier cart edit needs checking.')
        provider_unresolved=False
        if binding.workflow_id:
            tables=db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('provider_workflows_v1','provider_attempts_v1','provider_tool_admissions_v1')").fetchone()[0]
            if tables!=3 or not db.execute('SELECT 1 FROM provider_workflows_v1 WHERE workflow_id=? AND owner_id=?',(binding.workflow_id,uid)).fetchone():
                raise commerce.Rejected('Earlier workflow evidence is unavailable.')
            provider_unresolved=bool(db.execute("SELECT 1 FROM provider_attempts_v1 WHERE workflow_id=? AND state!='REPORTED' LIMIT 1",(binding.workflow_id,)).fetchone())
            pending=db.execute("SELECT 1 FROM provider_tool_admissions_v1 WHERE workflow_id=? AND state='ADMITTED' AND tool NOT IN ('view_cart','search_restaurants','get_menu','track_order') LIMIT 1",(binding.workflow_id,)).fetchone()
            if pending:raise commerce.Rejected('A previous operation remains unresolved.')
        fingerprint,version,intent,catalog=_facts(db,uid)
        changed=(fingerprint!=binding.state_fingerprint or version!=binding.cart_version or intent!=binding.intent_revision or
                 catalog['generation']!=binding.catalog_generation or catalog['revision']!=binding.catalog_revision)
        return {'request_id':request_id,'request_revision':binding.request_revision, 'state_changed':changed,
                'previous_provider_unresolved':provider_unresolved,
                'requires_fresh_search':True,'selection_authorized':False}


def delete(path,uid,request_id,expected_checkpoint_revision):
    """Delete the saved discovery draft and its checkpoint, not cart or orders."""
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not available(db):raise commerce.Rejected('Checkpoint unavailable.')
        changed=db.execute('DELETE FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=? AND checkpoint_revision=?',
                           (request_id,uid,expected_checkpoint_revision)).rowcount
        if changed!=1:raise commerce.Rejected('Checkpoint unavailable or changed.')
        db.execute('DELETE FROM commerce_requests WHERE request_id=? AND user_id=?',(request_id,uid))


def purge_expired(path,uid,*,limit=64):
    """Delete a bounded batch of this owner's expired drafts and checkpoints."""
    if type(limit) is not int or not 1<=limit<=64:raise ValueError('Invalid purge limit.')
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if not available(db):return {'deleted':0,'has_more':False}
        rows=db.execute('SELECT request_id FROM request_checkpoints_v1 WHERE owner_id=? AND expires_at<=? ORDER BY expires_at LIMIT ?',
                        (uid,time.time(),limit+1)).fetchall()
        ids=[row[0] for row in rows[:limit]]
        for request_id in ids:
            db.execute('DELETE FROM request_checkpoints_v1 WHERE request_id=? AND owner_id=?',(request_id,uid))
            db.execute('DELETE FROM commerce_requests WHERE request_id=? AND user_id=? AND expires_at<=?',(request_id,uid,time.time()))
        return {'deleted':len(ids),'has_more':len(rows)>limit}
