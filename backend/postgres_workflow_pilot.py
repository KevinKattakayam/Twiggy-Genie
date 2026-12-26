"""Isolated PostgreSQL workflow admission pilot; not the application storage path.

Uses libpq parameter binding and a separate PostgreSQL schema.  This pilot does
not migrate users, carts, orders or SQLite data, and is not production-ready.
Connection strings are supplied by the operator and are never logged.
"""
from contextlib import contextmanager
import ctypes
import ctypes.util
import re
import time

_ID=re.compile(r'^[A-Za-z0-9_-]{16,80}$')
_HEX=re.compile(r'^[0-9a-f]{64}$')

class StorageUnavailable(Exception): pass
class AdmissionRejected(Exception): pass


def _libpq():
    name=ctypes.util.find_library('pq')
    if not name:raise StorageUnavailable('PostgreSQL client library unavailable')
    lib=ctypes.CDLL(name)
    ptr=ctypes.c_void_p; char=ctypes.c_char_p; integer=ctypes.c_int
    for fn,args,result in (
        ('PQconnectdb',[char],ptr),('PQstatus',[ptr],integer),('PQfinish',[ptr],None),
        ('PQexec',[ptr,char],ptr),('PQexecParams',[ptr,char,integer,ptr,ptr,ptr,ptr,integer],ptr),
        ('PQresultStatus',[ptr],integer),('PQntuples',[ptr],integer),('PQnfields',[ptr],integer),
        ('PQgetvalue',[ptr,integer,integer],char),('PQgetisnull',[ptr,integer,integer],integer),
        ('PQclear',[ptr],None)):
        function=getattr(lib,fn);function.argtypes=args;function.restype=result
    return lib

class Connection:
    def __init__(self,conninfo):
        if not isinstance(conninfo,str) or not conninfo:raise StorageUnavailable('PostgreSQL connection unavailable')
        self.lib=_libpq();self.handle=self.lib.PQconnectdb(conninfo.encode())
        if not self.handle:raise StorageUnavailable('PostgreSQL connection unavailable')
        if self.lib.PQstatus(self.handle)!=0:
            self.close();raise StorageUnavailable('PostgreSQL connection unavailable')
    def close(self):
        if self.handle:self.lib.PQfinish(self.handle);self.handle=None
    def _result(self,result):
        if not result:raise StorageUnavailable('PostgreSQL operation unavailable')
        try:
            if self.lib.PQresultStatus(result) not in (1,2):raise StorageUnavailable('PostgreSQL operation unavailable')
            return [tuple(None if self.lib.PQgetisnull(result,i,j) else self.lib.PQgetvalue(result,i,j).decode('utf-8')
                          for j in range(self.lib.PQnfields(result))) for i in range(self.lib.PQntuples(result))]
        finally:self.lib.PQclear(result)
    def static(self,sql):
        return self._result(self.lib.PQexec(self.handle,sql.encode()))
    def params(self,sql,values):
        encoded=[None if v is None else str(v).encode() for v in values]
        if any(v is not None and b'\x00' in v for v in encoded):raise AdmissionRejected('Invalid value')
        array=(ctypes.c_char_p*len(encoded))(*encoded)
        return self._result(self.lib.PQexecParams(self.handle,sql.encode(),len(encoded),None,array,None,None,0))

@contextmanager
def connection(conninfo):
    db=Connection(conninfo)
    try:yield db
    finally:db.close()

@contextmanager
def transaction(db):
    db.static('BEGIN')
    try:
        yield
        db.static('COMMIT')
    except BaseException:
        try:db.static('ROLLBACK')
        except StorageUnavailable:pass
        raise


def _identity(owner,workflow):
    if type(owner) is not int or owner<1 or not isinstance(workflow,str) or not _ID.fullmatch(workflow):raise AdmissionRejected('Invalid workflow scope')

def _worker(worker):
    if not isinstance(worker,str) or not _HEX.fullmatch(worker):raise AdmissionRejected('Invalid worker digest')

def _now(now):
    import math
    now=time.time() if now is None else now
    if type(now) not in (int,float) or not math.isfinite(now):raise AdmissionRejected('Invalid time')
    return now


def migrate(conninfo):
    """Apply the isolated, ordered pilot migration under a database-wide lock."""
    with connection(conninfo) as db,transaction(db):
        db.static('SELECT pg_advisory_xact_lock(71422,1)')
        db.static('''CREATE SCHEMA IF NOT EXISTS twiggy_workflow_pilot;
          CREATE TABLE IF NOT EXISTS twiggy_workflow_pilot.migrations(version INTEGER PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS twiggy_workflow_pilot.workflows(
            owner_id BIGINT NOT NULL,workflow_id TEXT NOT NULL, deadline DOUBLE PRECISION NOT NULL,
            max_attempts INTEGER NOT NULL CHECK(max_attempts BETWEEN 1 AND 100),
            max_tokens BIGINT NOT NULL CHECK(max_tokens BETWEEN 1 AND 1000000000),
            attempts INTEGER NOT NULL DEFAULT 0,charged_tokens BIGINT NOT NULL DEFAULT 0,
            unknown_usage BOOLEAN NOT NULL DEFAULT FALSE,cancelled BOOLEAN NOT NULL DEFAULT FALSE,
            lease_worker TEXT,lease_fence BIGINT NOT NULL DEFAULT 0,lease_until DOUBLE PRECISION,
            PRIMARY KEY(owner_id,workflow_id));
          CREATE TABLE IF NOT EXISTS twiggy_workflow_pilot.attempts(
            owner_id BIGINT NOT NULL,workflow_id TEXT NOT NULL,attempt_id TEXT NOT NULL,
            estimated_input BIGINT NOT NULL,reserved_output BIGINT NOT NULL,
            reported_input BIGINT,reported_output BIGINT,state TEXT NOT NULL CHECK(state IN ('RESERVED','REPORTED','UNKNOWN')),
            PRIMARY KEY(owner_id,workflow_id,attempt_id),
            FOREIGN KEY(owner_id,workflow_id) REFERENCES twiggy_workflow_pilot.workflows(owner_id,workflow_id));
          INSERT INTO twiggy_workflow_pilot.migrations(version) VALUES(1) ON CONFLICT DO NOTHING''')


def create(conninfo,owner,workflow,deadline,max_attempts,max_tokens):
    _identity(owner,workflow)
    if type(max_attempts) is not int or not 1<=max_attempts<=100 or type(max_tokens) is not int or not 1<=max_tokens<=1_000_000_000:raise AdmissionRejected('Invalid limits')
    deadline=_now(deadline)
    with connection(conninfo) as db,transaction(db):
        rows=db.params('''INSERT INTO twiggy_workflow_pilot.workflows(owner_id,workflow_id,deadline,max_attempts,max_tokens)
           VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING RETURNING workflow_id''',(owner,workflow,deadline,max_attempts,max_tokens))
        if not rows:raise AdmissionRejected('Workflow already exists')


def acquire(conninfo,owner,workflow,worker,*,now=None,seconds=30):
    _identity(owner,workflow);_worker(worker);now=_now(now)
    if type(seconds) is not int or not 1<=seconds<=300:raise AdmissionRejected('Invalid lease')
    with connection(conninfo) as db,transaction(db):
        rows=db.params('''UPDATE twiggy_workflow_pilot.workflows SET lease_worker=$3,lease_fence=lease_fence+1,lease_until=$4+$5
           WHERE owner_id=$1 AND workflow_id=$2 AND cancelled=FALSE AND deadline>$4
           AND (lease_until IS NULL OR lease_until<=$4) RETURNING lease_fence''',(owner,workflow,worker,now,seconds))
        if not rows:raise AdmissionRejected('Lease unavailable')
        return int(rows[0][0])


def reserve(conninfo,owner,workflow,worker,fence,attempt,estimated_input,reserved_output,*,now=None):
    _identity(owner,workflow);_worker(worker);now=_now(now)
    if not isinstance(attempt,str) or not _ID.fullmatch(attempt) or type(fence) is not int or fence<1 or any(type(v) is not int or not 0<=v<=1_000_000_000 for v in (estimated_input,reserved_output)):
        raise AdmissionRejected('Invalid reservation')
    with connection(conninfo) as db,transaction(db):
        # Lock first, then read attempts with a fresh READ COMMITTED statement
        # snapshot. Competing workers cannot miss an unresolved reservation.
        if not db.params('SELECT 1 FROM twiggy_workflow_pilot.workflows WHERE owner_id=$1 AND workflow_id=$2 FOR UPDATE',(owner,workflow)):
            raise AdmissionRejected('Workflow unavailable')
        if db.params('SELECT 1 FROM twiggy_workflow_pilot.attempts WHERE owner_id=$1 AND workflow_id=$2 AND attempt_id=$3',(owner,workflow,attempt)):
            raise AdmissionRejected('Attempt identity already used')
        if db.params("SELECT 1 FROM twiggy_workflow_pilot.attempts WHERE owner_id=$1 AND workflow_id=$2 AND state='RESERVED' LIMIT 1",(owner,workflow)):
            raise AdmissionRejected('A previous attempt needs reconciliation')
        rows=db.params('''UPDATE twiggy_workflow_pilot.workflows SET attempts=attempts+1,charged_tokens=charged_tokens+$6+$7
           WHERE owner_id=$1 AND workflow_id=$2 AND lease_worker=$3 AND lease_fence=$4 AND lease_until>$5 AND deadline>$5
             AND NOT cancelled AND NOT unknown_usage AND attempts<max_attempts AND charged_tokens+$6+$7<=max_tokens
           RETURNING attempts,charged_tokens''',(owner,workflow,worker,fence,now,estimated_input,reserved_output))
        if not rows:raise AdmissionRejected('Admission unavailable')
        db.params('''INSERT INTO twiggy_workflow_pilot.attempts(owner_id,workflow_id,attempt_id,estimated_input,reserved_output,state)
                     VALUES($1,$2,$3,$4,$5,'RESERVED')''',(owner,workflow,attempt,estimated_input,reserved_output))
        return {'attempts':int(rows[0][0]),'charged_tokens':int(rows[0][1])}


def finish(conninfo,owner,workflow,worker,fence,attempt,usage=None,*,now=None):
    _identity(owner,workflow);_worker(worker);now=_now(now)
    if not isinstance(attempt,str) or not _ID.fullmatch(attempt) or type(fence) is not int or fence<1:raise AdmissionRejected('Invalid attempt')
    if usage is not None and (not isinstance(usage,tuple) or len(usage)!=2 or any(type(v) is not int or not 0<=v<=1_000_000_000 for v in usage)):
        raise AdmissionRejected('Invalid usage')
    with connection(conninfo) as db,transaction(db):
        # Lock the workflow first, consistently with reserve/cancel.
        rows=db.params('''SELECT 1 FROM twiggy_workflow_pilot.workflows WHERE owner_id=$1 AND workflow_id=$2 AND lease_worker=$3
                            AND lease_fence=$4 AND lease_until>$5 AND deadline>$5 FOR UPDATE''',(owner,workflow,worker,fence,now))
        if not rows:raise AdmissionRejected('Lease unavailable')
        if usage is None:
            rows=db.params("UPDATE twiggy_workflow_pilot.attempts SET state='UNKNOWN' WHERE owner_id=$1 AND workflow_id=$2 AND attempt_id=$3 AND state='RESERVED' RETURNING 1",(owner,workflow,attempt))
            if not rows:raise AdmissionRejected('Attempt unavailable')
            db.params('UPDATE twiggy_workflow_pilot.workflows SET unknown_usage=TRUE WHERE owner_id=$1 AND workflow_id=$2',(owner,workflow))
        else:
            rows=db.params("""UPDATE twiggy_workflow_pilot.attempts SET state='REPORTED',reported_input=$4,reported_output=$5
                   WHERE owner_id=$1 AND workflow_id=$2 AND attempt_id=$3 AND state='RESERVED' RETURNING estimated_input,reserved_output""",(owner,workflow,attempt,*usage))
            if not rows:raise AdmissionRejected('Attempt unavailable')
            delta=sum(usage)-int(rows[0][0])-int(rows[0][1])
            db.params('UPDATE twiggy_workflow_pilot.workflows SET charged_tokens=charged_tokens+$3 WHERE owner_id=$1 AND workflow_id=$2',(owner,workflow,delta))


def inspect(conninfo,owner,workflow):
    _identity(owner,workflow)
    with connection(conninfo) as db:
        rows=db.params('''SELECT attempts,charged_tokens,unknown_usage,cancelled,lease_fence FROM twiggy_workflow_pilot.workflows
                           WHERE owner_id=$1 AND workflow_id=$2''',(owner,workflow))
        if not rows:raise AdmissionRejected('Workflow unavailable')
        row=rows[0]
        return {'attempts':int(row[0]),'charged_tokens':int(row[1]),'unknown_usage':row[2]=='t','cancelled':row[3]=='t','lease_fence':int(row[4])}


def cancel(conninfo,owner,workflow):
    _identity(owner,workflow)
    with connection(conninfo) as db,transaction(db):
        rows=db.params('UPDATE twiggy_workflow_pilot.workflows SET cancelled=TRUE WHERE owner_id=$1 AND workflow_id=$2 RETURNING 1',(owner,workflow))
        if not rows:raise AdmissionRejected('Workflow unavailable')
