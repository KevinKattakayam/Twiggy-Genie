"""Opt-in ordering of eligible consequential operation evidence.

The transaction journal orders only these enrolled capture paths; it does not
claim coverage of other operations or an observed tail. Existing authenticated
handlers reconstruct the committed facts and leave admission fenced.
"""
from contextlib import closing,contextmanager
from hashlib import sha256
from importlib import import_module
import fcntl,json,os,re,stat
from pathlib import Path
from backend import evidence_auth_v14 as auth,order_evidence_export as dest,restore_lab
from backend.dev_api import connect

# Source registrations are protocol capabilities, not customer-specific rules.
# The allowlist controls SQL names, evidence identity and recovery dispatch in
# one place; source names from a journal never become arbitrary imports or SQL.
SOURCES={
    'placement':('placement_reconstruction_policy_v1','placement_reconstruction_evidence_v1',
                 'backend.placement_reconstruction_evidence',('user_id','confirmation_hash'),True),
    'group_checkout':('group_checkout_reconstruction_policy_v1','group_checkout_reconstruction_evidence_v1',
                      'backend.group_checkout_reconstruction',('group_id','checkout_id'),True),
    'cancellation':('cancel_reconstruction_policy_v1','cancel_reconstruction_evidence_v1',
                    'backend.cancellation_reconstruction_evidence',('user_id','operation_id'),False),
    'proposal':('proposal_reconstruction_policy_v1','proposal_reconstruction_evidence_v1',
                'backend.proposal_reconstruction_evidence',('user_id','proposal_hash'),False),
    'cart': ('cart_evidence_policy_v1', 'cart_reconstruction_evidence_v1',
             'backend.cart_reconstruction_evidence', ('user_id', 'operation_id'), False),
}
TYPES=frozenset(SOURCES)
TABLES={name:spec[1] for name,spec in SOURCES.items()}

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(value):return sha256(canonical(value).encode()).hexdigest()
def identity(body):return sha256(('ordered-reconstruction-v1:'+digest(body)).encode()).hexdigest()[:32]


def enable(path,backup_path,reference,key_directory):
    backup=Path(backup_path)
    if not backup.is_absolute() or backup.is_symlink() or not backup.is_file():raise dest.EvidenceError('Backup unavailable.')
    checksum=restore_lab._hash(backup)
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);keys=record.get('cart_evidence_auth_v1');auth._validate_policy(keys)
        if record['state']!='READY':raise dest.EvidenceError('Recovery authority unavailable.')
        fd,_=auth._directory(key_directory,(keys['key_directory_device'],keys['key_directory_inode']));os.close(fd)
        with closing(connect(path,mode='rw')) as db,db:
            db.execute('BEGIN IMMEDIATE');binding=getattr(db,'recovery_binding',None);destination=dest._policy(db)
            if (not isinstance(binding,dict) or not destination or destination[5]!=canonical(binding) or
                (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch'))):
                raise dest.EvidenceError('Recovery authority differs.')
            auth._isolate(key_directory,destination[1],key_expected=(keys['key_directory_device'],keys['key_directory_inode']),evidence_expected=(destination[3],destination[4]))
            wanted=(str(backup),checksum,canonical(binding))
            existing=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM ordered_reconstruction_policy_v1 WHERE id=1').fetchone()
            if existing:
                if tuple(existing)!=wanted:raise dest.EvidenceError('Ordered recovery policy already configured.')
                return {'status':'ALREADY_ENABLED','coverage':'SELECTED_STREAMS_ONLY'}
            streams=[]
            for stream,(table,_,_,_,required) in SOURCES.items():
                policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM '+table+' WHERE id=1').fetchone()
                if policy is None:
                    if required:raise dest.EvidenceError('Required source reconstruction policy is unavailable.')
                    continue
                if tuple(policy)!=wanted:raise dest.EvidenceError('Source reconstruction policy must use the same backup.')
                streams.append(stream)
            with closing(restore_lab._connect(backup)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Backup identity differs.')
                for table in (TABLES[stream] for stream in streams):
                    if db.execute('SELECT sequence,payload_sha256 FROM '+table+' ORDER BY sequence').fetchall()!=saved.execute('SELECT sequence,payload_sha256 FROM '+table+' ORDER BY sequence').fetchall():
                        raise dest.EvidenceError('Source evidence changed after backup; ordering cannot be enrolled.')
            if db.execute('SELECT 1 FROM ordered_reconstruction_journal_v1 LIMIT 1').fetchone():raise dest.EvidenceError('Earlier ordering evidence exists.')
            db.execute('INSERT INTO ordered_reconstruction_policy_v1 VALUES(1,?,?,?)',wanted)
            db.executemany('INSERT INTO ordered_reconstruction_streams_v1(source_type) VALUES(?)',[(stream,) for stream in streams])
    return {'status':'ENABLED','coverage':'SELECTED_STREAMS_ONLY','tail':'UNKNOWN'}


def capture(db,kind,source_sequence,source_id,source_checksum,before,gap):
    """Append in the same transaction as the source effect and evidence."""
    policy=db.execute('SELECT backup_sha256,recovery_binding FROM ordered_reconstruction_policy_v1 WHERE id=1').fetchone()
    if not policy:return
    if not db.in_transaction or kind not in TYPES or type(source_sequence) is not int or source_sequence<1 or not re.fullmatch('[0-9a-f]{32}',source_id) or not re.fullmatch('[0-9a-f]{64}',source_checksum):
        raise dest.EvidenceError('Ordered capture unavailable.')
    enrolled=db.execute('SELECT 1 FROM ordered_reconstruction_streams_v1 WHERE source_type=?',(kind,)).fetchone()
    if not enrolled:
        if SOURCES[kind][4]:raise dest.EvidenceError('Ordered source enrollment unavailable.')
        # An optional source configured after ordering began cannot be
        # retroactively treated as complete. Preserve the effect, but make
        # the unsupported interval explicit and block later reconstruction.
        gap=True
    binding=getattr(db,'recovery_binding',None)
    if canonical(binding)!=policy[1] or before!={'binding':binding,'backup_sha256':policy[0]}:raise dest.EvidenceError('Ordered backup authority changed.')
    last=db.execute('SELECT sequence,payload_sha256 FROM ordered_reconstruction_journal_v1 ORDER BY sequence DESC LIMIT 1').fetchone()
    sequence=last[0]+1 if last else 1
    body={'version':1,'sequence':sequence,'previous':last[1] if last else None,'kind':kind,'source_sequence':source_sequence,
          'source_id':source_id,'source_sha256':source_checksum,'before':before,'coverage':'GAP' if gap else 'CAPTURED'}
    _validate(body)
    db.execute('INSERT INTO ordered_reconstruction_journal_v1 VALUES(?,?,?,?,?)',(sequence,canonical(body),digest(body),kind,source_id))


def _validate(body):
    try:
        if set(body)!={'version','sequence','previous','kind','source_sequence','source_id','source_sha256','before','coverage'}:raise ValueError()
        if (type(body['version']) is not int or body['version']!=1 or type(body['sequence']) is not int or body['sequence']<1 or
            type(body['source_sequence']) is not int or body['source_sequence']<1 or body['kind'] not in TYPES or body['coverage'] not in ('CAPTURED','GAP') or
            not re.fullmatch('[0-9a-f]{32}',body['source_id']) or not re.fullmatch('[0-9a-f]{64}',body['source_sha256'])):raise ValueError()
        if (body['sequence']==1 and body['previous'] is not None) or (body['sequence']>1 and not isinstance(body['previous'],str)) or (body['previous'] is not None and not re.fullmatch('[0-9a-f]{64}',body['previous'])):raise ValueError()
        if set(body['before'])!={'binding','backup_sha256'} or not isinstance(body['before']['binding'],dict) or not re.fullmatch('[0-9a-f]{64}',body['before']['backup_sha256']):raise ValueError()
    except (TypeError,KeyError,ValueError):raise dest.EvidenceError('Ordered evidence invalid.') from None


def export(path,sequence,reference,key_directory):
    if type(sequence) is not int or sequence<1:raise dest.EvidenceError('Ordered sequence invalid.')
    with closing(connect(path,mode='ro')) as db:
        row=db.execute('SELECT payload,payload_sha256 FROM ordered_reconstruction_journal_v1 WHERE sequence=?',(sequence,)).fetchone();policy=dest._policy(db)
        if not row or not policy:raise dest.EvidenceError('Ordered evidence unavailable.')
        body=json.loads(row[0]);_validate(body);checksum=row[1]
        enrollment=db.execute('SELECT backup_sha256,recovery_binding FROM ordered_reconstruction_policy_v1 WHERE id=1').fetchone()
        if (digest(body)!=checksum or body['sequence']!=sequence or not enrollment or
            (body['before']['backup_sha256'],canonical(body['before']['binding']))!=tuple(enrollment) or
            canonical(body['before']['binding'])!=policy[5] or canonical(getattr(db,'recovery_binding',None))!=policy[5]):
            raise dest.EvidenceError('Ordered evidence changed.')
        table=TABLES[body['kind']]
        source=db.execute('SELECT payload,payload_sha256 FROM '+table+' WHERE sequence=?',(body['source_sequence'],)).fetchone()
        if not source or source[1]!=body['source_sha256']:raise dest.EvidenceError('Ordered source evidence unavailable.')
        try:
            source_body=json.loads(source[0])
            if digest(source_body)!=source[1] or _source_before(source_body)!=body['before']:raise ValueError()
            spec=SOURCES[body['kind']]
            source_handler=import_module(spec[2])
            source_id=source_handler._id(*(source_body[field] for field in spec[3]))
            source_gap=bool(source_body.get('coverage'))
            unscoped=(not spec[4] and not db.execute(
                'SELECT 1 FROM ordered_reconstruction_streams_v1 WHERE source_type=?',(body['kind'],)).fetchone())
            if source_id!=body['source_id'] or (source_gap or unscoped)!=(body['coverage']=='GAP'):raise ValueError()
        except (ValueError,TypeError,KeyError):raise dest.EvidenceError('Ordered source evidence changed.') from None
        previous=db.execute('SELECT payload,payload_sha256 FROM ordered_reconstruction_journal_v1 WHERE sequence=?',(sequence-1,)).fetchone() if sequence>1 else None
        if sequence>1 and (not previous or digest(json.loads(previous[0]))!=previous[1] or body['previous']!=previous[1]):raise dest.EvidenceError('Ordered evidence prefix changed.')
    identifier=identity(body);payload=dest._json({'body':body,'sha256':checksum,'authenticity':'UNSIGNED'})+b'\n'
    with auth.publication_guard(reference,policy):dest._write(policy,identifier,payload)
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding'];keys=record.get('cart_evidence_auth_v1');auth._validate_policy(keys)
        if (record['state']!='READY' or (record['deployment'],record['database'],record['epoch'])!=(binding['deployment'],binding['database'],binding['epoch']) or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')!=key_directory):raise dest.EvidenceError('Ordered signing authority unavailable.')
        stream=record.setdefault('ordered_reconstruction_v1',{}).setdefault(policy[0],{'destination_device':policy[3],'destination_inode':policy[4],'entries':{}})
        if (stream['destination_device'],stream['destination_inode'])!=(policy[3],policy[4]):raise dest.EvidenceError('Ordered destination changed.')
        entries=stream['entries'];entry={'evidence_id':identifier,'sha256':checksum}
        if body['coverage']=='GAP':entry['coverage']='GAP'
        if len(entries)>=1000 and str(sequence) not in entries:raise dest.EvidenceError('Ordered evidence capacity exhausted.')
        if str(sequence) in entries and entries[str(sequence)]!=entry:raise dest.EvidenceError('Ordered evidence conflicts.')
        auth.sign_locked(record,keys,policy,body,sequence,identifier,checksum,purpose='twiggy.ordered-reconstruction')
        entries[str(sequence)]=entry;restore_lab._write(ref,record)
    return {'status':'GAP_RECORDED' if body['coverage']=='GAP' else 'EXPORTED','evidence_id':identifier,'sequence':sequence,'coverage':'SELECTED_STREAMS_ONLY','tail':'UNKNOWN'}


def _read_envelope(path):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink():raise restore_lab.RecoveryBlocked('Ordered evidence path invalid.')
    try:
        fd,_=dest._directory(str(path.parent))
        try:envelope=json.loads(dest._read(fd,path.name))
        finally:os.close(fd)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED':raise ValueError()
        body=envelope['body'];_validate(body)
        if digest(body)!=envelope['sha256'] or path.name!=identity(body)+'.json':raise ValueError()
        return body,envelope['sha256']
    except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Ordered evidence invalid.') from None


@contextmanager
def _coordinator_lock(reference):
    ref=restore_lab._directory(reference);path=ref.with_name(ref.name+'.ordered.lock')
    try:
        fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1:
            os.close(fd);raise restore_lab.RecoveryBlocked('Ordered coordinator lock invalid.')
        try:
            fcntl.flock(fd,fcntl.LOCK_EX);yield
        finally:
            fcntl.flock(fd,fcntl.LOCK_UN);os.close(fd)
    except OSError:raise restore_lab.RecoveryBlocked('Ordered coordinator lock unavailable.') from None


def _source_before(body):
    """Select the shared backup binding; sources may bind additional facts."""
    before=body['before']
    return {'binding':before['binding'],'backup_sha256':before['backup_sha256']}


def _source_record(directory,body):
    path=Path(directory)/(body['source_id']+'.json')
    try:
        fd,_=dest._directory(str(path.parent))
        try:envelope=json.loads(dest._read(fd,path.name))
        finally:os.close(fd)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED' or envelope['sha256']!=body['source_sha256'] or digest(envelope['body'])!=body['source_sha256']:
            raise ValueError()
        if _source_before(envelope['body'])!=body['before']:raise ValueError()
        return path, envelope['body']
    except (OSError,TypeError,KeyError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Source evidence differs from ordered capture.') from None


def _dispatch(database,reference,source,backup_path,key_directory,kind,*,ordered_successor=None,verify_only=False):
    if kind not in SOURCES:raise restore_lab.RecoveryBlocked('Ordered operation is unsupported.')
    handler=import_module(SOURCES[kind][2])
    if kind == 'cart':
        return handler.reconstruct_fenced(database, reference, source, backup_path,
                                         key_directory=key_directory, require_authenticated=True,
                                         ordered_successor=ordered_successor, verify_only=verify_only)
    if kind == 'proposal':
        return handler.reconstruct_fenced(database,reference,source,backup_path,key_directory,
                                          ordered_successor=ordered_successor,verify_only=verify_only)
    return handler.reconstruct_fenced(database,reference,source,backup_path,key_directory,
                                      verify_only=verify_only)


def reconstruct_fenced(database,reference,evidence_path,backup_path,key_directory):
    """Apply one signed journal entry in order via existing fenced handlers."""
    evidence=Path(evidence_path);body,checksum=_read_envelope(evidence)
    if body['coverage']!='CAPTURED':raise restore_lab.RecoveryBlocked('Ordered evidence records a coverage gap.')
    with _coordinator_lock(reference):
        with restore_lab._lock(reference,True) as ref:
            record=restore_lab._read(ref);binding=body['before']['binding'];sequence=body['sequence']
            if (record['state']!='RECONCILIATION_REQUIRED' or record.get('backup_sha256')!=body['before']['backup_sha256'] or
                (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1) or restore_lab._hash(backup_path)!=record['backup_sha256']):
                raise restore_lab.RecoveryBlocked('Ordered recovery authority differs.')
            matches=[(name,stream) for name,stream in record.get('ordered_reconstruction_v1',{}).items()
                if stream.get('entries',{}).get(str(sequence))=={'evidence_id':identity(body),'sha256':checksum}]
            if len(matches)!=1:raise restore_lab.RecoveryBlocked('Ordered evidence anchor unavailable.')
            stream_id,stream=matches[0];entries=stream['entries']
            if sequence>1000 or any(str(i) not in entries or entries[str(i)].get('coverage') for i in range(1,sequence+1)):
                raise restore_lab.RecoveryBlocked('Ordered evidence prefix is missing or incomplete.')
            policy=(stream_id,str(evidence.parent),None,stream['destination_device'],stream['destination_inode'],canonical(binding))
            try:auth.verify_locked(record,policy,identity(body),checksum,sequence,body,key_directory,required=True,purpose='twiggy.ordered-reconstruction')
            except dest.EvidenceError:raise restore_lab.RecoveryBlocked('Ordered authentication failed.') from None
            prior=[];previous=None
            with closing(restore_lab._connect(database)) as db:
                if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']) or db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise restore_lab.RecoveryBlocked('Restored database invalid.')
                for i in range(1,sequence):
                    row=db.execute('SELECT payload,payload_sha256 FROM ordered_reconstruction_applied_v1 WHERE sequence=?',(i,)).fetchone()
                    try:
                        if not row:raise ValueError()
                        item=json.loads(row[0]);_validate(item);anchor=entries[str(i)]
                        if (item['sequence']!=i or item['previous']!=previous or item['coverage']!='CAPTURED' or
                            digest(item)!=row[1] or anchor!={'evidence_id':identity(item),'sha256':row[1]} or item['before']!=body['before']):raise ValueError()
                        auth.verify_locked(record,policy,identity(item),row[1],i,item,key_directory,required=True,purpose='twiggy.ordered-reconstruction')
                        table=TABLES[item['kind']]
                        source=db.execute('SELECT payload_sha256 FROM '+table+' WHERE sequence=?',(item['source_sequence'],)).fetchone()
                        if source!=(item['source_sha256'],):raise ValueError()
                        prior.append(item);previous=row[1]
                    except (KeyError,TypeError,ValueError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Earlier ordered operation is missing or inconsistent.') from None
                if body['previous']!=previous:raise restore_lab.RecoveryBlocked('Ordered operation dependency differs.')
                existing=db.execute('SELECT payload,payload_sha256 FROM ordered_reconstruction_applied_v1 WHERE sequence=?',(sequence,)).fetchone()
                if existing and (existing[1]!=checksum or existing[0]!=canonical(body)):raise restore_lab.RecoveryBlocked('Ordered operation conflicts.')
        # The separate coordinator lock is held across each handler, while the
        # reference lock is released because the existing handlers acquire it.
        records = [(item, *_source_record(evidence.parent, item)) for item in prior]
        source, target_payload = _source_record(evidence.parent, body)
        # Each verified successor can stand in for its own preceding cart
        # snapshot. Keep chains per owner so independent effects interleaved
        # in the common journal do not discard that evidence.
        cart_successors = {}
        if body['kind'] == 'cart':
            target_owner = target_payload.get('user_id')
            target_operation = target_payload.get('operation_id')
            if type(target_owner) is not int or target_owner < 1 or not isinstance(target_operation, str):
                raise restore_lab.RecoveryBlocked('Ordered cart identity is invalid.')
            with closing(restore_lab._connect(database)) as db:
                applied = db.execute(
                    'SELECT payload_sha256 FROM cart_reconstruction_evidence_v1 WHERE user_id=? AND operation_id=?',
                    (target_owner, target_operation),
                ).fetchone()
            if applied == (body['source_sha256'],):
                _dispatch(database, reference, source, backup_path, key_directory, 'cart', verify_only=True)
                cart_successors[target_owner] = target_payload
        for item, prior_source, payload in reversed(records):
            kind = item['kind']
            owner = payload.get('user_id')
            if kind == 'cart' and (type(owner) is not int or owner < 1):
                raise restore_lab.RecoveryBlocked('Ordered cart identity is invalid.')
            successor = cart_successors.get(owner) if kind in ('cart','proposal') else None
            prior_result=_dispatch(database,reference,prior_source,backup_path,key_directory,item['kind'],
                                   ordered_successor=successor, verify_only=True)
            if prior_result.get('status')!='ALREADY_RECONSTRUCTED':raise restore_lab.RecoveryBlocked('Earlier operation could not be verified.')
            if kind == 'cart':
                cart_successors[owner] = payload
            elif kind in ('proposal', 'placement'):
                # These handlers can change the individual's cart outside the
                # direct-edit contract. Do not infer continuity across them.
                cart_successors.pop(owner, None)
            elif kind not in ('cancellation', 'group_checkout'):
                # Future operation kinds must declare their effect before
                # they can be treated as independent of direct cart state.
                cart_successors.clear()
        result=_dispatch(database,reference,source,backup_path,key_directory,body['kind'])
        if result.get('status') not in ('RECONSTRUCTED','ALREADY_RECONSTRUCTED'):raise restore_lab.RecoveryBlocked('Ordered operation outcome unavailable.')
        with restore_lab._lock(reference,True) as ref:
            fresh=restore_lab._read(ref)
            if (fresh['state']!='RECONCILIATION_REQUIRED' or fresh.get('backup_sha256')!=body['before']['backup_sha256'] or
                (fresh.get('deployment'),fresh.get('database'),fresh.get('epoch'))!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1) or
                restore_lab._hash(backup_path)!=body['before']['backup_sha256'] or
                fresh.get('ordered_reconstruction_v1',{}).get(stream_id,{}).get('entries',{}).get(str(sequence))!={'evidence_id':identity(body),'sha256':checksum}):
                raise restore_lab.RecoveryBlocked('Ordered authority changed.')
            try:auth.verify_locked(fresh,policy,identity(body),checksum,sequence,body,key_directory,required=True,purpose='twiggy.ordered-reconstruction')
            except dest.EvidenceError:raise restore_lab.RecoveryBlocked('Ordered authentication changed.') from None
            with closing(restore_lab._connect(database)) as db,db:
                db.execute('BEGIN IMMEDIATE')
                if restore_lab._metadata(db)!=(fresh['deployment'],fresh['database'],fresh['epoch']):raise restore_lab.RecoveryBlocked('Restored database invalid.')
                for item in prior:
                    row=db.execute('SELECT payload,payload_sha256 FROM ordered_reconstruction_applied_v1 WHERE sequence=?',(item['sequence'],)).fetchone()
                    if row!=(canonical(item),digest(item)):raise restore_lab.RecoveryBlocked('Earlier ordered operation changed.')
                existing=db.execute('SELECT payload,payload_sha256 FROM ordered_reconstruction_applied_v1 WHERE sequence=?',(sequence,)).fetchone()
                if existing and existing!=(canonical(body),checksum):raise restore_lab.RecoveryBlocked('Ordered operation conflicts.')
                if not existing:db.execute('INSERT INTO ordered_reconstruction_applied_v1 VALUES(?,?,?)',(sequence,canonical(body),checksum))
        return {'status':'ALREADY_RECONSTRUCTED' if existing else 'RECONSTRUCTED','admission':'BLOCKED',
                'delivery':'RECONCILIATION_REQUIRED','coverage':'SELECTED_STREAMS_ONLY','tail':'UNKNOWN'}


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Order eligible signed commerce reconstructions; never reopens admission.')
    parser.add_argument('action',choices=('enable','export','reconstruct'));parser.add_argument('--database',required=True)
    parser.add_argument('--reference',required=True);parser.add_argument('--key-directory',required=True)
    parser.add_argument('--backup');parser.add_argument('--sequence',type=int);parser.add_argument('--evidence')
    args=parser.parse_args()
    if args.action=='enable':
        if not args.backup:parser.error('enable requires --backup')
        result=enable(args.database,args.backup,args.reference,args.key_directory)
    elif args.action=='export':
        if args.sequence is None:parser.error('export requires --sequence')
        result=export(args.database,args.sequence,args.reference,args.key_directory)
    else:
        if not args.backup or not args.evidence:parser.error('reconstruct requires --backup and --evidence')
        result=reconstruct_fenced(args.database,args.reference,args.evidence,args.backup,args.key_directory)
    print(canonical(result))


if __name__=='__main__':main()
