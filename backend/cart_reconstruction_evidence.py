"""Opt-in evidence for identified local SQLite cart changes.

Capture is inside the commerce transaction; publication is a separate write.
Files are unsigned, potentially sensitive, and cannot prove completeness after
primary loss. This module never automatically replays requests or reopens
admission. Restore is restricted to the existing fenced laboratory protocol.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from backend import cart_lifecycle, order_evidence_export as destination, restore_lab
from backend.dev_api import connect


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def _digest(value):
    return sha256(_canonical(value).encode()).hexdigest()


def _id(uid, operation_id):
    return sha256(('cart-evidence-v1:' + str(uid) + ':' + operation_id).encode()).hexdigest()[:32]


def _binding(db):
    return getattr(db,'recovery_binding',None)


def enable(path, backup_path):
    """Enable capture for an enrolled primary and an existing verified backup.

    Existing operations are not retroactive. A configured mode-0700 evidence
    destination and the existing external recovery reference are required.
    """
    backup=Path(backup_path)
    if not backup.is_absolute() or backup.is_symlink() or not backup.is_file():
        raise destination.EvidenceError('A regular absolute backup is required.')
    digest=restore_lab._hash(backup)
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        binding=_binding(db); policy=destination._policy(db)
        if not isinstance(binding,dict) or not policy or policy[5]!=_canonical(binding):
            raise destination.EvidenceError('Enrolled recovery and evidence destination are required.')
        with closing(restore_lab._connect(backup)) as saved:
            if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):
                raise destination.EvidenceError('Backup identity or integrity differs.')
        old=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM cart_evidence_policy_v1 WHERE id=1').fetchone()
        if old:
            if tuple(old)!=(str(backup),digest,_canonical(binding)):raise destination.EvidenceError('Cart evidence policy is already configured.')
            return {'status':'ALREADY_ENABLED'}
        db.execute('INSERT INTO cart_evidence_policy_v1 VALUES(1,?,?,?,?)',(str(backup),digest,_canonical(binding),time.time()))
    return {'status':'ENABLED'}


# The comparison remains local; none of these values or low-entropy hashes
# are placed in the external evidence. Unknown or changed dependencies block
# capture instead of asserting that an old backup is current.
_SCOPE_TABLES=('users','accounts','cart_settings','cart_item_limits','cart_order_diet',
               'cart_unverified_spice','cart_spice_levels','delivery_points',
               'meal_intents','meal_allocations','meal_allocation_fingerprints',
               'customer_preferences_v1','preference_learning_v1',
               'development_catalog','catalog_revision_state')


def _check_backup_scope(db,backup_path,digest,uid,binding):
    if restore_lab._hash(backup_path)!=digest:
        raise destination.EvidenceError('Backup integrity changed.')
    with closing(restore_lab._connect(backup_path)) as backup:
        if restore_lab._metadata(backup)!=(binding['deployment'],binding['database'],binding['epoch']):
            raise destination.EvidenceError('Backup identity changed.')
        for table in _SCOPE_TABLES:
            has_current=bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone())
            has_backup=bool(backup.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone())
            if has_current!=has_backup:raise destination.EvidenceError('Backup authority schema differs.')
            if not has_current:continue
            where='' if table in ('development_catalog','catalog_revision_state') else (' WHERE id=?' if table=='users' else ' WHERE user_id=?')
            args=() if not where else (uid,)
            current=db.execute('SELECT * FROM '+table+where,args).fetchall()
            saved=backup.execute('SELECT * FROM '+table+where,args).fetchall()
            if table=='cart_settings':
                current=[tuple(r[:1]+r[2:]) for r in current];saved=[tuple(r[:1]+r[2:]) for r in saved]
            if current!=saved:raise destination.EvidenceError('Current requirements or catalog differ from backup.')
    if restore_lab._hash(backup_path)!=digest:
        raise destination.EvidenceError('Backup changed during validation.')


def capture_before(db,uid):
    """Snapshot only bounded cart facts, when explicitly enabled."""
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM cart_evidence_policy_v1 WHERE id=1').fetchone()
    if not policy:return None
    if _canonical(_binding(db))!=policy[2]:raise destination.EvidenceError('Cart evidence recovery binding changed.')
    _check_backup_scope(db,policy[0],policy[1],uid,_binding(db))
    settings=db.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    items=db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id',(uid,)).fetchall()
    if settings is None or len(items)>100:raise destination.EvidenceError('Cart evidence scope is unavailable.')
    return {'backup_sha256':policy[1],'binding':json.loads(policy[2]),'version':settings[1],'items':[list(x) for x in items]}


def capture_committed(db,uid,operation_id,workflow,dish,quantity,action,version,request_hash,before):
    if before is None:return
    if not db.in_transaction:raise destination.EvidenceError('Cart evidence requires the mutation transaction.')
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM cart_evidence_policy_v1 WHERE id=1').fetchone()
    if not policy or policy[1]!=before['backup_sha256'] or policy[2]!=_canonical(before['binding']):
        raise destination.EvidenceError('Cart evidence policy changed.')
    # A mutation that altered any non-cart dependency is outside this narrow
    # reconstruction domain, even if it began with a matching backup.
    _check_backup_scope(db,policy[0],policy[1],uid,before['binding'])
    after_settings=db.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    after_items=db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id',(uid,)).fetchall()
    if action=='add':
        journal=db.execute('SELECT * FROM cart_operations_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        dispatch=db.execute('SELECT * FROM cart_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        recovery=db.execute('SELECT * FROM cart_dispatch_recovery_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        outbox=db.execute('SELECT * FROM cart_outbox_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        rows={'journal':list(journal) if journal else None,'dispatch':list(dispatch) if dispatch else None,
              'recovery':list(recovery) if recovery else None,'outbox':list(outbox) if outbox else None}
    else:
        edit=db.execute('SELECT * FROM cart_edit_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        safe_edit=list(edit) if edit else None
        if safe_edit:
            # A historical worker digest/fence is authority material, not
            # required to preserve an already committed outcome.
            safe_edit[7]=None;safe_edit[8]=None
        rows={'edit':safe_edit}
    body={'schema_version':1,'user_id':uid,'operation_id':operation_id,'workflow':workflow,'dish':dish,
          'quantity':quantity,'action':action,'expected_version':version,'request_hash':request_hash,
          'before':before,'after':{'version':after_settings[1],'items':[list(x) for x in after_items]},'rows':rows}
    _verify_body(body)
    raw=_canonical(body)
    checksum = sha256(raw.encode()).hexdigest()
    cursor=db.execute('INSERT INTO cart_reconstruction_evidence_v1(user_id,operation_id,request_hash,payload,payload_sha256,created_at) VALUES(?,?,?,?,?,?)',
               (uid,operation_id,request_hash,raw,checksum,time.time()))
    db.execute("INSERT INTO cart_evidence_delivery_v1(sequence,state) VALUES(?,'PENDING')",(cursor.lastrowid,))
    from backend import ordered_reconstruction
    ordered_reconstruction.capture(
        db, 'cart', cursor.lastrowid, _id(uid, operation_id), checksum,
        {'binding': before['binding'], 'backup_sha256': before['backup_sha256']}, False,
    )


def _verify_body(body):
    try:
        from backend import cart_edit_journal
        uid=body['user_id']; op=body['operation_id']; workflow=body['workflow']; dish=body['dish']
        quantity=body['quantity']; action=body['action']; version=body['expected_version']
        cart_lifecycle.identity(op);cart_lifecycle.identity(workflow)
        if type(uid) is not int or uid<1 or type(version) is not int or version<0 or not isinstance(dish,str) or not dish or len(dish)>120:raise ValueError()
        if action=='add':expected=cart_lifecycle.fingerprint(workflow,dish,quantity,version)
        elif action in ('set','remove'):expected=cart_edit_journal._request(workflow,dish,quantity,action,version)
        else:raise ValueError()
        if expected!=body['request_hash'] or body['schema_version']!=1:raise ValueError()
        pre=body['before'];post=body['after']; old={key:value for key,value in pre['items']}; new={key:value for key,value in post['items']}
        if len(old)!=len(pre['items']) or len(new)!=len(post['items']) or pre['version']!=version:raise ValueError()
        expected_items=old.copy()
        if action=='add':
            if type(quantity) is not int or not 1<=quantity<=20:raise ValueError()
            expected_items[dish]=expected_items.get(dish,0)+quantity
        elif action=='set':
            if dish not in old:raise ValueError()
            if quantity:expected_items[dish]=quantity
            else:del expected_items[dish]
        else:
            if dish not in old:raise ValueError()
            del expected_items[dish]
        if expected_items!=new or post['version']!=version+1 or any(type(q) is not int or not 1<=q<=20 for q in new.values()):raise ValueError()
        if not re.fullmatch('[0-9a-f]{64}',pre['backup_sha256']) or not isinstance(pre['binding'],dict):raise ValueError()
        rows=body['rows']
        if action=='add':
            j,d,r,o=(rows[x] for x in ('journal','dispatch','recovery','outbox'))
            event=sha256(('cart-add-v1:'+str(uid)+':'+op).encode()).hexdigest()
            if (not j or len(j)!=6 or j[:5]!=[uid,op,workflow,expected,version+1] or type(j[5]) is not int or
                not d or len(d)!=8 or d[:6]!=[uid,op,workflow,expected,version,'COMMITTED_PENDING_ACK'] or
                any(type(x) is not int for x in d[6:]) or
                not r or r!=[uid,op,_canonical(pre['binding'])] or
                not o or len(o)!=10 or o[:4]!=[event,uid,op,version+1] or type(o[4]) is not int or
                o[5:]!=['PENDING',0,None,None,None]):raise ValueError()
        else:
            e=rows['edit']
            if not e or len(e)!=13 or e[:6]!=[uid,op,workflow,expected,version,'COMMITTED_PENDING_ACK'] or e[6]!=_canonical(pre['binding']) or e[7:9]!=[None,None] or e[9:11]!=[version+1,new.get(dish,0)]:raise ValueError()
    except (KeyError,TypeError,ValueError,IndexError,cart_lifecycle.Conflict):
        raise destination.EvidenceError('Cart evidence is invalid or incomplete.') from None


def export(path,uid,operation_id):
    """Idempotently publish a committed capture to the configured destination.

    A worker failure after commit but before this operation leaves a gap. This
    operator call does not itself confer authority to reconstruct or reopen.
    """
    cart_lifecycle.identity(operation_id)
    with closing(connect(path,mode='ro')) as db:
        db.execute('BEGIN');policy=destination._policy(db)
        row=db.execute('SELECT payload,payload_sha256,sequence FROM cart_reconstruction_evidence_v1 WHERE user_id=? AND operation_id=?',(uid,operation_id)).fetchone()
        if not policy or not row:raise destination.EvidenceError('Committed cart evidence unavailable.')
        body=json.loads(row[0]);_verify_body(body)
        if sha256(row[0].encode()).hexdigest()!=row[1] or policy[5]!=_canonical(_binding(db)):raise destination.EvidenceError('Evidence or recovery binding changed.')
        identifier = _id(uid, operation_id)
        payload=destination._json({'body':body,'sha256':row[1],'authenticity':'UNSIGNED'})+b'\n'
    reference=os.environ.get('TWIGGY_RECOVERY_REFERENCE')
    if not reference:raise destination.EvidenceError('Recovery reference unavailable; export outcome is unknown.')
    # Prevent publication into a directory that contains signing keys, and
    # hold the reference lock while publishing so authentication cannot be
    # enabled concurrently between isolation validation and this write.
    from backend import evidence_auth_v14
    with evidence_auth_v14.publication_guard(reference,policy):
        destination._write(policy,identifier,payload)
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding']
        if (record['state']!='READY' or (record['deployment'],record['database'],record['epoch'])!=
                (binding.get('deployment'),binding.get('database'),binding.get('epoch'))):
            raise destination.EvidenceError('Recovery authority changed; export outcome is unknown.')
        anchored=record.setdefault('cart_evidence_v1',{})
        if not isinstance(anchored,dict) or len(anchored)>=1000 and identifier not in anchored:
            raise destination.EvidenceError('Recovery evidence capacity exhausted.')
        if identifier in anchored and anchored[identifier]!=row[1]:
            raise destination.EvidenceError('Conflicting evidence anchor.')
        anchored[identifier]=row[1]
        # The primary sequence is committed with the mutation.  Anchoring an
        # exported sequence can reveal gaps *within* this observed stream, but
        # cannot establish whether a later or uncaptured commit was lost.
        streams=record.setdefault('cart_evidence_coverage_v1',{})
        if not isinstance(streams,dict) or (len(streams)>=16 and policy[0] not in streams):
            raise destination.EvidenceError('Recovery coverage is unavailable.')
        if type(row[2]) is not int or not 1<=row[2]<=9223372036854775807:
            raise destination.EvidenceError('Recovery evidence sequence is invalid.')
        header={'version':1,'backup_sha256':body['before']['backup_sha256'],
                'binding':binding,'destination_device':policy[3],'destination_inode':policy[4]}
        stream=streams.get(policy[0])
        if stream is None:
            stream={**header,'entries':{}};streams[policy[0]]=stream
        if not isinstance(stream,dict) or any(stream.get(k)!=v for k,v in header.items()):
            raise destination.EvidenceError('Recovery coverage stream conflicts.')
        entries=stream.get('entries')
        if not isinstance(entries,dict) or (len(entries)>=1000 and str(row[2]) not in entries):
            raise destination.EvidenceError('Recovery coverage capacity exhausted.')
        entry={'evidence_id':identifier,'sha256':row[1]}
        if str(row[2]) in entries and entries[str(row[2])]!=entry:
            raise destination.EvidenceError('Recovery coverage sequence conflicts.')
        entries[str(row[2])]=entry
        auth=record.get('cart_evidence_auth_v1')
        if auth is not None:
            from backend import evidence_auth_v14
            evidence_auth_v14.sign_locked(record,auth,policy,body,row[2],identifier,row[1])
        elif os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY'):
            raise destination.EvidenceError('Evidence authentication policy unavailable.')
        restore_lab._write(ref,record)
    return {'status':'EXPORTED','evidence_id':identifier}


def inspect_coverage(reference,directory,*,key_directory=None,require_authenticated=False):
    """Inspect bounded exported cart evidence without access to the primary.

    An unsigned, owner-controlled reference can describe only observed exports.
    Even a contiguous verified stream cannot prove that no later or uncaptured
    mutation committed. The returned tail is therefore always UNKNOWN.
    """
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref)
        streams=record.get('cart_evidence_coverage_v1',{})
        anchors=record.get('cart_evidence_v1',{})
        if not isinstance(streams,dict) or len(streams)>16 or not isinstance(anchors,dict) or len(anchors)>1000:
            raise restore_lab.RecoveryBlocked('Recovery coverage is malformed')
        auth=record.get('cart_evidence_auth_v1')
        if require_authenticated and auth is None:
            raise restore_lab.RecoveryBlocked('Authenticated evidence is unavailable')
        if auth is not None:
            from backend import evidence_auth_v14
            try:evidence_auth_v14._validate_policy(auth)
            except destination.EvidenceError:raise restore_lab.RecoveryBlocked('Evidence authentication policy is invalid') from None
        if not streams:
            return {'status':'NO_INDEXED_EXPORTS','streams':0,'unindexed_anchors':len(anchors),
                    'missing_sequences':0,'unavailable_evidence':0,'tail':'UNKNOWN',
                    'scope':'EXPORTED_IDENTIFIED_CART_ONLY','authenticity':'ED25519_ENABLED_NO_EXPORTS' if auth else 'UNSIGNED'}
        verified_ids=set();missing=0;unavailable=0;observed=0;authenticated=0;unsigned=0;auth_invalid=0
        for stream_id,stream in streams.items():
            if not isinstance(stream_id,str) or not re.fullmatch('[0-9a-f]{32}',stream_id) or not isinstance(stream,dict):
                raise restore_lab.RecoveryBlocked('Recovery coverage is malformed')
            entries=stream.get('entries');binding=stream.get('binding');backup=stream.get('backup_sha256')
            device=stream.get('destination_device');inode=stream.get('destination_inode')
            if (stream.get('version')!=1 or not isinstance(entries,dict) or len(entries)>1000 or
                not isinstance(binding,dict) or not isinstance(backup,str) or not re.fullmatch('[0-9a-f]{64}',backup) or
                type(device) is not int or type(inode) is not int or
                (binding.get('deployment'),binding.get('database'))!=(record['deployment'],record['database']) or
                type(binding.get('epoch')) is not int or binding['epoch']>record['epoch']):
                raise restore_lab.RecoveryBlocked('Recovery coverage is malformed')
            try:fd,_=destination._directory(directory,(device,inode))
            except (OSError,destination.EvidenceError):raise restore_lab.RecoveryBlocked('Evidence destination unavailable') from None
            sequences=[]
            try:
                for key,entry in entries.items():
                    if (not isinstance(key,str) or not re.fullmatch('[1-9][0-9]{0,18}',key) or int(key)>9223372036854775807 or
                        not isinstance(entry,dict) or set(entry)!={'evidence_id','sha256'}):
                        raise restore_lab.RecoveryBlocked('Recovery coverage is malformed')
                    seq=int(key);sequences.append(seq);identifier=entry['evidence_id'];digest=entry['sha256']
                    if (not isinstance(identifier,str) or not re.fullmatch('[0-9a-f]{32}',identifier) or
                        not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest) or
                        identifier in verified_ids or anchors.get(identifier)!=digest):
                        raise restore_lab.RecoveryBlocked('Recovery coverage conflicts')
                    verified_ids.add(identifier);observed+=1
                    try:
                        envelope=json.loads(destination._read(fd,identifier+'.json'))
                        if (set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED' or
                            envelope['sha256']!=digest or _digest(envelope['body'])!=digest):raise ValueError()
                        body=envelope['body'];_verify_body(body)
                        actual=sha256(('cart-evidence-v1:'+str(body['user_id'])+':'+body['operation_id']).encode()).hexdigest()[:32]
                        if (actual!=identifier or body['before']['binding']!=binding or body['before']['backup_sha256']!=backup):raise ValueError()
                        if auth is not None or require_authenticated:
                            from backend import evidence_auth_v14
                            try:
                                destination_policy=(stream_id,directory,None,device,inode,_canonical(binding))
                                outcome=evidence_auth_v14.verify_locked(record,destination_policy,identifier,digest,seq,body,
                                    key_directory or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY'),required=require_authenticated)
                                if outcome=='ED25519_VERIFIED':authenticated+=1
                                else:unsigned+=1
                            except (OSError,ValueError,TypeError,KeyError,destination.EvidenceError):auth_invalid+=1
                    except (OSError,ValueError,TypeError,KeyError,destination.EvidenceError):
                        unavailable+=1
            finally:os.close(fd)
            if sequences:missing+=max(sequences)-len(sequences)
        unindexed=len(set(anchors)-verified_ids)
        return {'status':'GAPS_DETECTED' if missing or unavailable or unindexed or auth_invalid else 'OBSERVED_EXPORTS_VERIFIED',
                'streams':len(streams),'observed_exports':observed,'missing_sequences':missing,
                'unavailable_evidence':unavailable,'unindexed_anchors':unindexed,'tail':'UNKNOWN',
                'scope':'EXPORTED_IDENTIFIED_CART_ONLY',
                'authenticity':('UNSIGNED' if auth is None else 'AUTHENTICATION_INCOMPLETE' if auth_invalid or unavailable or unindexed
                                else 'MIXED' if unsigned and authenticated else 'UNSIGNED_LEGACY' if unsigned else 'ED25519_VERIFIED'),
                **({'authenticated_exports':authenticated,'unsigned_legacy_exports':unsigned,'invalid_authentication':auth_invalid} if auth is not None else {})}


def reconstruct_fenced(database,reference,evidence_path,backup_path,*,key_directory=None,require_authenticated=False,allow_unsigned_legacy=False,
                       ordered_successor=None, verify_only=False):
    """Apply one evidenced cart transition only to a fenced restored database.

    The external reference must contain the previously anchored digest. This
    experimental local protocol is unsigned and is not a production restore or
    proof that all committed operations were captured. Admission stays blocked.
    """
    evidence=Path(evidence_path)
    if not evidence.is_absolute() or evidence.is_symlink():raise restore_lab.RecoveryBlocked('Invalid evidence path')
    try:
        fd, _=destination._directory(str(evidence.parent))
        try:raw=destination._read(fd,evidence.name)
        finally:os.close(fd)
        envelope=json.loads(raw)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED':raise ValueError()
        body=envelope['body'];_verify_body(body)
        if _digest(body)!=envelope['sha256']:raise ValueError()
        uid=body['user_id'];op=body['operation_id']
        identifier = _id(uid, op)
        if evidence.name!=identifier+'.json':raise ValueError()
    except (OSError,ValueError,TypeError,KeyError,destination.EvidenceError):
        raise restore_lab.RecoveryBlocked('Cart evidence unavailable or invalid') from None
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref)
        binding=body['before']['binding']
        if (record['state']!='RECONCILIATION_REQUIRED' or
            (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1) or
            record.get('backup_sha256')!=body['before']['backup_sha256'] or
            record.get('cart_evidence_v1',{}).get(identifier)!=envelope['sha256']):
            raise restore_lab.RecoveryBlocked('Evidence, backup or recovery epoch differs')
        # A signed record is never downgraded to unsigned if its sidecar or
        # key ring is unavailable. Legacy unsigned recovery remains explicitly
        # available unless the operator requires authenticated evidence.
        auth=record.get('cart_evidence_auth_v1')
        authenticity='UNSIGNED'
        if auth is None and (require_authenticated or key_directory is not None or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')):
            raise restore_lab.RecoveryBlocked('Authenticated evidence policy is unavailable')
        if auth is not None or require_authenticated:
            from backend import evidence_auth_v14
            try:
                evidence_auth_v14._validate_policy(auth)
                legacy=(identifier in auth['legacy_ids'] and identifier not in auth['signatures'])
                if legacy and not require_authenticated and allow_unsigned_legacy:
                    authenticity='UNSIGNED_LEGACY'
                    matches=None
                else:
                    if legacy:raise evidence_auth_v14.AuthenticationError('Unsigned legacy evidence requires explicit authorization.')
                    matches=[]
                    for stream_id,stream in record.get('cart_evidence_coverage_v1',{}).items():
                        for seq,entry in stream.get('entries',{}).items():
                            if entry.get('evidence_id')==identifier and entry.get('sha256')==envelope['sha256']:
                                matches.append((stream_id,stream,int(seq)))
                    if len(matches)!=1:
                        raise evidence_auth_v14.AuthenticationError('Evidence sequence unavailable.')
                    stream_id,stream,seq=matches[0]
                    policy=(stream_id,str(evidence.parent),None,stream['destination_device'],stream['destination_inode'],_canonical(binding))
                    authenticity=evidence_auth_v14.verify_locked(record,policy,identifier,envelope['sha256'],seq,body,
                        key_directory or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY'),required=require_authenticated)
            except (KeyError,ValueError,TypeError,OSError,destination.EvidenceError):
                raise restore_lab.RecoveryBlocked('Evidence authentication unavailable or invalid') from None
        if restore_lab._hash(backup_path)!=record['backup_sha256']:
            raise restore_lab.RecoveryBlocked('Backup integrity differs')
        with closing(restore_lab._connect(backup_path)) as backup:
            if restore_lab._metadata(backup)!=(binding['deployment'],binding['database'],binding['epoch']) or backup.execute('PRAGMA integrity_check').fetchone()!=('ok',):
                raise restore_lab.RecoveryBlocked('Backup identity or integrity differs')
            baseline=backup.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
            if baseline is None:raise restore_lab.RecoveryBlocked('Backup cart settings unavailable')
        with closing(restore_lab._connect(database)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']) or db.execute('PRAGMA integrity_check').fetchone()!=('ok',):
                raise restore_lab.RecoveryBlocked('Restored database identity or integrity differs')
            try:_check_backup_scope(db,backup_path,record['backup_sha256'],uid,binding)
            except (destination.EvidenceError,OSError,sqlite3.Error):raise restore_lab.RecoveryBlocked('Restored authority differs from backup') from None
            settings=db.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
            if settings is None:raise restore_lab.RecoveryBlocked('Cart settings unavailable')
            if settings[:1]+settings[2:]!=baseline[:1]+baseline[2:]:
                raise restore_lab.RecoveryBlocked('Cart settings differ from backup')
            current={'version':settings[1],
                     'items':[list(x) for x in db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id',(uid,)).fetchall()]}
            prior=db.execute('SELECT request_hash,payload,payload_sha256 FROM cart_reconstruction_evidence_v1 WHERE user_id=? AND operation_id=?',(uid,op)).fetchone()
            if prior:
                # The coordinator supplies only a successor whose ordered
                # anchor and source digest it has independently verified.
                # This path never applies a transition.
                superseded = (verify_only and require_authenticated and ordered_successor is not None
                              and ordered_successor['user_id'] == uid
                              and ordered_successor['before'] == {**body['before'], **body['after']})
                if prior != (body['request_hash'], _canonical(body), envelope['sha256']) or (not superseded and current!=body['after']):
                    raise restore_lab.RecoveryBlocked('Previously reconstructed state differs')
                return {'status':'ALREADY_RECONSTRUCTED','admission':'BLOCKED','authenticity':authenticity}
            if verify_only:
                raise restore_lab.RecoveryBlocked('Earlier cart transition is missing.')
            if current!={key:body['before'][key] for key in ('version','items')}:
                raise restore_lab.RecoveryBlocked('Restored cart precondition differs')
            if db.execute('SELECT 1 FROM cart_operations_v1 WHERE user_id=? AND operation_id=?',(uid,op)).fetchone() or db.execute('SELECT 1 FROM cart_edit_dispatch_v1 WHERE user_id=? AND operation_id=?',(uid,op)).fetchone():
                raise restore_lab.RecoveryBlocked('Operation identity already exists')
            db.execute('DELETE FROM cart_items WHERE user_id=?',(uid,))
            db.executemany('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)',[(uid,*x) for x in body['after']['items']])
            if db.execute('UPDATE cart_settings SET version=? WHERE user_id=? AND version=?',(body['expected_version']+1,uid,body['expected_version'])).rowcount!=1:
                raise restore_lab.RecoveryBlocked('Cart revision changed')
            rows=body['rows']
            if body['action']=='add':
                for table,key in (('cart_operations_v1','journal'),('cart_dispatch_v1','dispatch'),('cart_dispatch_recovery_v1','recovery'),('cart_outbox_v1','outbox')):
                    row=rows[key];db.execute('INSERT INTO '+table+' VALUES('+','.join('?' for _ in row)+')',row)
            else:
                row=rows['edit'];db.execute('INSERT INTO cart_edit_dispatch_v1 VALUES('+','.join('?' for _ in row)+')',row)
            db.execute('INSERT INTO cart_reconstruction_evidence_v1(user_id,operation_id,request_hash,payload,payload_sha256,created_at) VALUES(?,?,?,?,?,?)',
                       (uid,op,body['request_hash'],_canonical(body),envelope['sha256'],time.time()))
            settings=db.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
            actual={'version':settings[1],
                    'items':[list(x) for x in db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id',(uid,)).fetchall()]}
            if actual!=body['after'] or settings[:1]+settings[2:]!=baseline[:1]+baseline[2:]:raise restore_lab.RecoveryBlocked('Reconstructed state failed verification')
            try:_check_backup_scope(db,backup_path,record['backup_sha256'],uid,binding)
            except (destination.EvidenceError,OSError,sqlite3.Error):raise restore_lab.RecoveryBlocked('Reconstructed authority differs from backup') from None
        with closing(restore_lab._connect(database)) as check:
            settings=check.execute('SELECT * FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
            actual={'version':settings[1],
                    'items':[list(x) for x in check.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id',(uid,)).fetchall()]}
            if actual!=body['after'] or settings[:1]+settings[2:]!=baseline[:1]+baseline[2:] or check.execute('PRAGMA integrity_check').fetchone()!=('ok',):
                raise restore_lab.RecoveryBlocked('Committed reconstruction verification failed')
        return {'status':'RECONSTRUCTED','admission':'BLOCKED','authenticity':authenticity}


def run_once(path,worker,*,now=None,lease_seconds=30):
    """Deliver at most one captured event with a durable fenced worker claim."""
    import math
    if not isinstance(worker,str) or not 1<=len(worker)<=128 or type(lease_seconds) not in (int,float) or not math.isfinite(lease_seconds) or not 1<=lease_seconds<=300:
        raise ValueError('Invalid worker or lease')
    logical=now
    now=time.time() if now is None else now
    with closing(connect(path,mode='rw')) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("""SELECT d.sequence,d.fence,e.user_id,e.operation_id,d.attempts
          FROM cart_evidence_delivery_v1 d JOIN cart_reconstruction_evidence_v1 e ON e.sequence=d.sequence
          WHERE (d.state='PENDING' OR (d.state='RETRY' AND d.next_attempt<=?) OR
                (d.state='CLAIMED' AND d.lease_until<=?))
          AND NOT EXISTS (SELECT 1 FROM cart_evidence_delivery_v1 older
                          WHERE older.sequence<d.sequence AND older.state!='DONE')
          ORDER BY d.sequence LIMIT 1""",(now,now)).fetchone()
        if not row:return {'status':'IDLE'}
        sequence,fence,uid,op,attempts=row
        if attempts>=8:
            db.execute("UPDATE cart_evidence_delivery_v1 SET state='DEAD',worker=NULL,lease_until=NULL WHERE sequence=?",(sequence,))
            return {'status':'DEAD'}
        fence+=1;attempts+=1
        db.execute("UPDATE cart_evidence_delivery_v1 SET state='CLAIMED',worker=?,fence=?,lease_until=?,attempts=? WHERE sequence=?",(worker,fence,now+lease_seconds,attempts,sequence))
    try:
        export(path,uid,op)
        checked=time.time() if logical is None else logical
        with closing(connect(path,mode='rw')) as db,db:
            db.execute('BEGIN IMMEDIATE')
            changed=db.execute("UPDATE cart_evidence_delivery_v1 SET state='DONE',worker=NULL,lease_until=NULL,acknowledged_at=? WHERE sequence=? AND state='CLAIMED' AND worker=? AND fence=? AND lease_until>?",(checked,sequence,worker,fence,checked)).rowcount
            return {'status':'DONE' if changed else 'UNKNOWN'}
    except Exception:
        checked=time.time() if logical is None else logical
        with closing(connect(path,mode='rw')) as db,db:
            db.execute('BEGIN IMMEDIATE')
            changed=db.execute("UPDATE cart_evidence_delivery_v1 SET state=?,worker=NULL,lease_until=NULL,next_attempt=? WHERE sequence=? AND state='CLAIMED' AND worker=? AND fence=? AND lease_until>?",('DEAD' if attempts>=8 else 'RETRY',checked+min(300,2**min(attempts,8)),sequence,worker,fence,checked)).rowcount
            return {'status':('DEAD' if attempts>=8 else 'RETRY') if changed else 'UNKNOWN'}


def main():
    """Inspect the locally available export index even when the primary is lost."""
    import argparse
    parser=argparse.ArgumentParser(description='Inspect observed cart evidence coverage; never reopens admission')
    parser.add_argument('--coverage-reference',required=True,help='Absolute recovery reference path')
    parser.add_argument('--coverage-directory',required=True,help='Configured private evidence directory')
    parser.add_argument('--key-directory',help='Trusted local evidence public key directory')
    parser.add_argument('--require-authenticated',action='store_true',help='Reject unsigned evidence')
    args=parser.parse_args()
    print(json.dumps(inspect_coverage(args.coverage_reference,args.coverage_directory,key_directory=args.key_directory,
                                      require_authenticated=args.require_authenticated),sort_keys=True))


if __name__=='__main__':main()
