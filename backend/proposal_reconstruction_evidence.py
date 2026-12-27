"""Backup-bound, authenticated reconstruction of reviewed SQLite cart changes.

The operator explicitly enables and exports this evidence. Only supported
proposals whose preconditions exist in the bound backup are reconstructable;
other applications remain available and record a coverage gap. Evidence contains
necessary order restrictions and must stay in the configured private directory.
Recovery restores facts, never replays a proposal, and does not reopen admission.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re

from backend import cart_reconstruction_evidence as cart_evidence, commerce
from backend import evidence_auth_v14 as auth, order_evidence_export as dest, restore_lab
from backend.dev_api import connect

SUPPORTED={'cart_edit','repair','recommendation_selection','conversational_requirements','compound_cart'}

def _canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def _hash(value):return sha256(_canonical(value).encode()).hexdigest()
def _id(uid,proposal):return sha256(('proposal-reconstruction-v1:'+str(uid)+':'+proposal).encode()).hexdigest()[:32]


def enable(path,backup_path,reference,key_directory):
    backup=Path(backup_path)
    if not backup.is_absolute() or backup.is_symlink() or not backup.is_file():raise dest.EvidenceError('Backup unavailable.')
    digest=restore_lab._hash(backup)
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);policy=record.get('cart_evidence_auth_v1');auth._validate_policy(policy)
        if record['state']!='READY':raise dest.EvidenceError('Recovery authority unavailable.')
        fd,_=auth._directory(key_directory,(policy['key_directory_device'],policy['key_directory_inode']));os.close(fd)
        with closing(connect(path,mode='rw')) as db,db:
            db.execute('BEGIN IMMEDIATE');binding=getattr(db,'recovery_binding',None);destination=dest._policy(db)
            if (not isinstance(binding,dict) or not destination or destination[5]!=_canonical(binding) or
                (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch'))):raise dest.EvidenceError('Recovery authority differs.')
            auth._isolate(key_directory,destination[1],key_expected=(policy['key_directory_device'],policy['key_directory_inode']),evidence_expected=(destination[3],destination[4]))
            with closing(restore_lab._connect(backup)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Backup identity differs.')
            wanted=(str(backup),digest,_canonical(binding))
            row=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM proposal_reconstruction_policy_v1 WHERE id=1').fetchone()
            if row:
                if tuple(row)!=wanted:raise dest.EvidenceError('Proposal evidence policy already configured.')
                return {'status':'ALREADY_ENABLED'}
            db.execute('INSERT INTO proposal_reconstruction_policy_v1 VALUES(1,?,?,?)',wanted)
    return {'status':'ENABLED'}


def _state(db,uid):
    settings=db.execute('SELECT version,budget_paise,request_allergens,max_eta_minutes FROM cart_settings WHERE user_id=?',(uid,)).fetchone()
    if not settings:raise ValueError('Cart state unavailable.')
    result={'settings':list(settings),'items':[list(r) for r in db.execute('SELECT dish_id,quantity FROM cart_items WHERE user_id=? ORDER BY dish_id',(uid,))]}
    for table,columns in (('cart_item_limits','per_item_budget_paise'),('cart_order_diet','request_diet'),('cart_unverified_spice','user_id'),('cart_spice_levels','min_spice_level,max_spice_level')):
        row=db.execute('SELECT '+columns+' FROM '+table+' WHERE user_id=?',(uid,)).fetchone()
        result[table]=list(row) if row is not None else None
    attempt=db.execute('SELECT proposal_hash,expires_at,outcome FROM contract_attempts WHERE user_id=?',(uid,)).fetchone()
    result['attempt']=list(attempt) if attempt else None
    if len(result['items'])>100:raise ValueError('Cart exceeds evidence scope.')
    return result


def _proposal(db,uid,ident):
    return db.execute('SELECT state_hash,proposal,expires_at,consumed FROM cart_proposals WHERE token_hash=? AND user_id=?',(ident,uid)).fetchone()


def _compound_meal_matches(db,saved,uid,proposal):
    """Require the same complete meal guard in the live/restored state and backup."""
    from backend import proposals
    def meal_row(connection):
        exists=connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meal_intents'").fetchone()
        return connection.execute('SELECT revision,state FROM meal_intents WHERE user_id=?',(uid,)).fetchone() if exists else None
    try:
        return (proposals.ordinary_repair_meal_revision(saved,uid)==proposal.get('ordinary_meal_revision')
                and proposals.ordinary_repair_meal_revision(db,uid)==proposal.get('ordinary_meal_revision')
                and meal_row(saved)==meal_row(db))
    except commerce.Rejected:
        return False


def _expected(saved,uid,ident,before,record):
    """Independently check supported post-state using the saved reviewed facts."""
    from backend import proposals
    proposal=json.loads(record[1]);kind=proposal['kind']
    if kind not in SUPPORTED:raise ValueError('Unsupported proposal.')
    expected=json.loads(_canonical(before));expected['settings'][0]+=1
    if kind in ('cart_edit','repair','recommendation_selection','compound_cart'):
        items=proposal['items']
        if not isinstance(items,dict) or any(not isinstance(k,str) or not k or type(v) is not int or not 1<=v<=20 for k,v in items.items()):raise ValueError('Invalid reviewed items.')
        expected['items']=[[k,v] for k,v in sorted(items.items())]
    if kind in ('conversational_requirements','compound_cart'):
        # This pure validation does not apply or replay the customer request.
        old=before['settings'];limit=before['cart_item_limits'];diet=before['cart_order_diet'];spice=before['cart_spice_levels']
        conf={'version':old[0],'budget_paise':old[1],'request_allergens':json.loads(old[2]),'max_eta_minutes':old[3],
              'per_item_budget_paise':limit[0] if limit else None,'request_diet':diet[0] if diet else None,
              'spice_required':before['cart_unverified_spice'] is not None,
              'min_spice_level':spice[0] if spice else None,'max_spice_level':spice[1] if spice else None}
        trial=proposals.narrow_order_constraints(conf,proposal['order_restrictions'],user=commerce.profile(saved,uid))
        expected['settings']=[old[0]+1,trial['budget_paise'],commerce.canonical(trial['request_allergens']),trial['max_eta_minutes']]
        expected['cart_item_limits']=[trial['per_item_budget_paise']]
        if trial.get('request_diet'):expected['cart_order_diet']=[trial['request_diet']]
        expected['cart_unverified_spice']=[uid] if trial.get('spice_required') else None
        low,high=trial.get('min_spice_level'),trial.get('max_spice_level')
        expected['cart_spice_levels']=None if low is None and high is None else [low,high]
    if expected['attempt'] and expected['attempt'][0]==ident and expected['attempt'][2] is None:expected['attempt'][2]='APPLIED'
    return expected


def capture_before(db,uid,ident,proposal):
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM proposal_reconstruction_policy_v1 WHERE id=1').fetchone()
    if not policy:return None
    binding=getattr(db,'recovery_binding',None)
    if not db.in_transaction or _canonical(binding)!=policy[2] or restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Proposal backup authority changed.')
    current=_proposal(db,uid,ident);state=_state(db,uid);covered=False
    with closing(restore_lab._connect(policy[0])) as saved:
        if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise dest.EvidenceError('Backup identity differs.')
        prior=_proposal(saved,uid,ident)
        if proposal.get('kind') in SUPPORTED and prior==current and prior and prior[3]==0 and _state(saved,uid)==state:
            covered=True
            if proposal.get('kind')=='compound_cart':
                # Compound edits are fenced by the meal intent as well as cart
                # state. A backup without that exact guard cannot supply the
                # preconditions for reconstructing the committed operation.
                covered=_compound_meal_matches(db,saved,uid,proposal)
            if proposal.get('kind')=='recommendation_selection':
                request_id=proposal.get('request_id')
                current_request=db.execute('SELECT * FROM commerce_requests WHERE request_id=? AND user_id=?',(request_id,uid)).fetchone() if request_id else None
                if not current_request or current_request!=saved.execute('SELECT * FROM commerce_requests WHERE request_id=? AND user_id=?',(request_id,uid)).fetchone():covered=False
    try:cart_evidence._check_backup_scope(db,policy[0],policy[1],uid,binding)
    except dest.EvidenceError:covered=False
    if restore_lab._hash(policy[0])!=policy[1]:raise dest.EvidenceError('Proposal backup changed.')
    return {'backup_path':policy[0],'backup_sha256':policy[1],'binding':binding,'covered':covered,'state':state}


def capture_committed(db,uid,ident,before):
    if before is None:return
    policy=db.execute('SELECT backup_path,backup_sha256,recovery_binding FROM proposal_reconstruction_policy_v1 WHERE id=1').fetchone()
    if (not db.in_transaction or not policy or tuple(policy)!=(before['backup_path'],before['backup_sha256'],_canonical(before['binding'])) or restore_lab._hash(before['backup_path'])!=before['backup_sha256']):raise dest.EvidenceError('Proposal backup authority changed.')
    outcome=db.execute('SELECT original_state_hash,proposal_kind,result_cart_version,committed_at FROM proposal_operation_outcomes_v1 WHERE user_id=? AND proposal_hash=?',(uid,ident)).fetchone()
    if not outcome:raise dest.EvidenceError('Proposal outcome unavailable.')
    after=_state(db,uid);covered=before['covered']
    if covered:
        try:
            with closing(restore_lab._connect(before['backup_path'])) as saved:
                record=_proposal(saved,uid,ident)
                covered=(record is not None and record[0]==outcome[0] and json.loads(record[1])['kind']==outcome[1]
                         and _expected(saved,uid,ident,before['state'],record)==after and outcome[2]==after['settings'][0] and outcome[3]<record[2])
        except (ValueError,TypeError,KeyError,commerce.Rejected):covered=False
    if restore_lab._hash(before['backup_path'])!=before['backup_sha256']:raise dest.EvidenceError('Proposal backup changed.')
    body={'schema_version':1,'user_id':uid,'proposal_hash':ident,'before':{'binding':before['binding'],'backup_sha256':before['backup_sha256']}}
    if covered:body.update(kind=outcome[1],original_state_hash=outcome[0],after=after,committed_at=outcome[3])
    else:body['coverage']='PRECONDITIONS_OR_KIND_NOT_IN_BACKUP'
    _validate(body)
    cursor=db.execute('INSERT INTO proposal_reconstruction_evidence_v1(user_id,proposal_hash,payload,payload_sha256) VALUES(?,?,?,?)',(uid,ident,_canonical(body),_hash(body)))
    from backend import ordered_reconstruction
    ordered_reconstruction.capture(db,'proposal',cursor.lastrowid,_id(uid,ident),_hash(body),body['before'],not covered)


def _validate(body):
    try:
        gap=body.get('coverage')=='PRECONDITIONS_OR_KIND_NOT_IN_BACKUP';common={'schema_version','user_id','proposal_hash','before'}
        if set(body)!=(common|({'coverage'} if gap else {'kind','original_state_hash','after','committed_at'})):raise ValueError()
        b=body['before']
        if (type(body['schema_version']) is not int or body['schema_version']!=1 or type(body['user_id']) is not int or body['user_id']<1 or
            not re.fullmatch('[0-9a-f]{64}',body['proposal_hash']) or set(b)!={'binding','backup_sha256'} or
            not isinstance(b['binding'],dict) or not re.fullmatch('[0-9a-f]{64}',b['backup_sha256'])):raise ValueError()
        if not gap and (body['kind'] not in SUPPORTED or not re.fullmatch('[0-9a-f]{64}',body['original_state_hash']) or
            not isinstance(body['after'],dict) or type(body['committed_at']) not in (int,float) or not math.isfinite(body['committed_at'])):raise ValueError()
    except (TypeError,ValueError,KeyError):raise dest.EvidenceError('Proposal evidence invalid.') from None


def export(path,uid,ident,reference,key_directory):
    if type(uid) is not int or uid<1 or not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{64}',ident):raise dest.EvidenceError('Proposal identity invalid.')
    with closing(connect(path,mode='ro')) as db:
        row=db.execute('SELECT sequence,payload,payload_sha256 FROM proposal_reconstruction_evidence_v1 WHERE user_id=? AND proposal_hash=?',(uid,ident)).fetchone();policy=dest._policy(db)
        if not row or not policy:raise dest.EvidenceError('Proposal evidence unavailable.')
        sequence,raw,digest=row;body=json.loads(raw);_validate(body)
        if (_hash(body)!=digest or body['user_id']!=uid or body['proposal_hash']!=ident or
            _canonical(body['before']['binding'])!=policy[5] or _canonical(getattr(db,'recovery_binding',None))!=policy[5]):raise dest.EvidenceError('Proposal evidence changed.')
    identifier=_id(uid,ident);payload=dest._json({'body':body,'sha256':digest,'authenticity':'UNSIGNED'})+b'\n'
    with auth.publication_guard(reference,policy):dest._write(policy,identifier,payload)
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding'];a=record.get('cart_evidence_auth_v1');auth._validate_policy(a)
        if (record['state']!='READY' or (record['deployment'],record['database'],record['epoch'])!=(binding['deployment'],binding['database'],binding['epoch']) or os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')!=key_directory):raise dest.EvidenceError('Proposal signing authority unavailable.')
        stream=record.setdefault('proposal_reconstruction_v1',{}).setdefault(policy[0],{'destination_device':policy[3],'destination_inode':policy[4],'entries':{}})
        if (stream['destination_device'],stream['destination_inode'])!=(policy[3],policy[4]):raise dest.EvidenceError('Proposal destination changed.')
        entries=stream['entries'];entry={'evidence_id':identifier,'sha256':digest}
        if body.get('coverage'):entry['coverage']='GAP'
        if len(entries)>=1000 and str(sequence) not in entries:raise dest.EvidenceError('Proposal evidence capacity exhausted.')
        if str(sequence) in entries and entries[str(sequence)]!=entry:raise dest.EvidenceError('Proposal evidence conflicts.')
        auth.sign_locked(record,a,policy,body,sequence,identifier,digest,purpose='twiggy.proposal-reconstruction')
        entries[str(sequence)]=entry;restore_lab._write(ref,record)
    return {'status':'GAP_RECORDED' if body.get('coverage') else 'EXPORTED','evidence_id':identifier,'sequence':sequence,'tail':'UNKNOWN'}


def _backup_record(saved,body):
    row=_proposal(saved,body['user_id'],body['proposal_hash'])
    if (not row or row[3]!=0 or row[0]!=body['original_state_hash'] or body['committed_at']>=row[2] or
        json.loads(row[1]).get('kind')!=body['kind']):raise ValueError('Backup proposal unavailable.')
    before=_state(saved,body['user_id'])
    if _expected(saved,body['user_id'],body['proposal_hash'],before,row)!=body['after']:raise ValueError('Proposal transition differs.')
    return row,before


def _restored(db,saved,body,binding,*,ordered_successor=None):
    uid=body['user_id'];ident=body['proposal_hash'];row,_=_backup_record(saved,body)
    if body['kind']=='compound_cart' and not _compound_meal_matches(db,saved,uid,json.loads(row[1])):return False
    actual=_proposal(db,uid,ident)
    state=_state(db,uid)
    expected_state=body['after']
    if ordered_successor is not None:
        # The ordered coordinator verifies this authenticated, already-applied
        # cart successor first. Its before image must join the proposal's after
        # image exactly; none of the proposal's restriction/approval facts may
        # be waived merely because a later cart edit exists.
        try:
            if (ordered_successor['user_id']!=uid or
                ordered_successor['before']!={**body['before'],
                    'version':expected_state['settings'][0], 'items':expected_state['items']}):return False
            expected_state=json.loads(_canonical(expected_state))
            expected_state['settings'][0]=state['settings'][0]
            expected_state['items']=state['items']
        except (KeyError,TypeError):return False
    if not actual or tuple(actual)!=(*row[:3],1) or state!=expected_state:return False
    expected=(body['original_state_hash'],body['kind'],body['after']['settings'][0],_canonical(binding),None,None,body['committed_at'])
    outcome=db.execute('SELECT original_state_hash,proposal_kind,result_cart_version,recovery_binding,workflow_id,fencing_token,committed_at FROM proposal_operation_outcomes_v1 WHERE user_id=? AND proposal_hash=?',(uid,ident)).fetchone()
    return outcome==expected


def _write_state(db,uid,state):
    settings=state['settings']
    if db.execute('UPDATE cart_settings SET version=?,budget_paise=?,request_allergens=?,max_eta_minutes=? WHERE user_id=?',(*settings,uid)).rowcount!=1:raise ValueError('Cart settings unavailable.')
    db.execute('DELETE FROM cart_items WHERE user_id=?',(uid,))
    db.executemany('INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(?,?,?)',[(uid,d,q) for d,q in state['items']])
    tables=(('cart_item_limits','per_item_budget_paise'),('cart_order_diet','request_diet'),('cart_unverified_spice',''),('cart_spice_levels','min_spice_level,max_spice_level'))
    for table,columns in tables:
        db.execute('DELETE FROM '+table+' WHERE user_id=?',(uid,));values=state[table]
        if values is not None:
            if table=='cart_unverified_spice':db.execute('INSERT INTO cart_unverified_spice(user_id) VALUES(?)',(uid,))
            else:db.execute('INSERT INTO '+table+'(user_id,'+columns+') VALUES('+','.join('?' for _ in range(len(values)+1))+')',(uid,*values))
    db.execute('DELETE FROM contract_attempts WHERE user_id=?',(uid,))
    if state['attempt'] is not None:db.execute('INSERT INTO contract_attempts(user_id,proposal_hash,expires_at,outcome) VALUES(?,?,?,?)',(uid,*state['attempt']))


def reconstruct_fenced(database,reference,evidence_path,backup_path,key_directory,*,verify_only=False,ordered_successor=None):
    evidence=Path(evidence_path)
    if not evidence.is_absolute() or evidence.is_symlink():raise restore_lab.RecoveryBlocked('Proposal evidence path invalid.')
    try:
        fd,_=dest._directory(str(evidence.parent))
        try:envelope=json.loads(dest._read(fd,evidence.name))
        finally:os.close(fd)
        if set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED':raise ValueError()
        body=envelope['body'];_validate(body);digest=envelope['sha256'];uid=body['user_id'];ident=body['proposal_hash'];identifier=_id(uid,ident)
        if body.get('coverage') or _hash(body)!=digest or evidence.name!=identifier+'.json':raise ValueError()
    except (OSError,TypeError,ValueError,KeyError,dest.EvidenceError):raise restore_lab.RecoveryBlocked('Proposal evidence invalid or outside coverage.') from None
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);binding=body['before']['binding']
        if (record['state']!='RECONCILIATION_REQUIRED' or record.get('backup_sha256')!=body['before']['backup_sha256'] or
            (record['deployment'],record['database'],record['epoch'])!=(binding.get('deployment'),binding.get('database'),binding.get('epoch',-2)+1)):
            raise restore_lab.RecoveryBlocked('Proposal recovery authority differs.')
        matches=[(name,stream,seq) for name,stream in record.get('proposal_reconstruction_v1',{}).items() for seq,entry in stream.get('entries',{}).items() if entry=={'evidence_id':identifier,'sha256':digest}]
        if len(matches)!=1:raise restore_lab.RecoveryBlocked('Proposal evidence anchor unavailable.')
        stream_id,stream,raw_sequence=matches[0]
        try:
            sequence=int(raw_sequence)
            if str(sequence)!=raw_sequence or not 1<=sequence<=1000 or any(str(i) not in stream['entries'] or stream['entries'][str(i)].get('coverage') for i in range(1,sequence+1)):raise ValueError()
            policy=(stream_id,str(evidence.parent),None,stream['destination_device'],stream['destination_inode'],_canonical(binding))
            auth.verify_locked(record,policy,identifier,digest,sequence,body,key_directory,required=True,purpose='twiggy.proposal-reconstruction')
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
            with closing(restore_lab._connect(backup_path)) as saved:
                if restore_lab._metadata(saved)!=(binding['deployment'],binding['database'],binding['epoch']) or saved.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError()
                original,baseline=_backup_record(saved,body)
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
        except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError,commerce.Rejected):raise restore_lab.RecoveryBlocked('Proposal authentication or backup invalid.') from None
        recovered={'deployment':record['deployment'],'database':record['database'],'epoch':record['epoch']}
        with closing(restore_lab._connect(database)) as db,db,closing(restore_lab._connect(backup_path)) as saved:
            db.execute('PRAGMA foreign_keys=ON');db.execute('BEGIN IMMEDIATE')
            if restore_lab._metadata(db)!=(record['deployment'],record['database'],record['epoch']) or db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise restore_lab.RecoveryBlocked('Restored database invalid.')
            for i in range(1,sequence):
                try:
                    entry=stream['entries'][str(i)];prior=db.execute('SELECT payload,payload_sha256 FROM proposal_reconstruction_evidence_v1 WHERE sequence=?',(i,)).fetchone()
                    if not prior or prior[1]!=entry['sha256']:raise ValueError()
                    previous=json.loads(prior[0]);_validate(previous)
                    if (previous.get('coverage') or _hash(previous)!=prior[1] or _id(previous['user_id'],previous['proposal_hash'])!=entry['evidence_id'] or
                        previous['before']['binding']!=binding or previous['before']['backup_sha256']!=record['backup_sha256']):raise ValueError()
                    auth.verify_locked(record,policy,entry['evidence_id'],prior[1],i,previous,key_directory,required=True,purpose='twiggy.proposal-reconstruction')
                    if not _restored(db,saved,previous,recovered):raise ValueError()
                except (OSError,KeyError,TypeError,ValueError,dest.EvidenceError,commerce.Rejected):raise restore_lab.RecoveryBlocked('Earlier proposal evidence is missing or inconsistent.') from None
            if restore_lab._hash(backup_path)!=record['backup_sha256']:raise restore_lab.RecoveryBlocked('Proposal backup changed during verification.')
            prior=db.execute('SELECT payload_sha256 FROM proposal_reconstruction_evidence_v1 WHERE sequence=?',(sequence,)).fetchone()
            if prior:
                if prior[0]!=digest or not _restored(db,saved,body,recovered,ordered_successor=ordered_successor if verify_only else None):raise restore_lab.RecoveryBlocked('Reconstructed proposal differs.')
                return {'status':'ALREADY_RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','tail':'UNKNOWN'}
            if verify_only:
                raise restore_lab.RecoveryBlocked('Earlier ordered operation has not been reconstructed.')
            try:
                cart_evidence._check_backup_scope(db,backup_path,record['backup_sha256'],uid,binding)
                current=_proposal(db,uid,ident)
                if not current or tuple(current)!=(*original[:3],1) or _state(db,uid)!=baseline:raise ValueError()
                if body['kind']=='compound_cart' and not _compound_meal_matches(db,saved,uid,json.loads(original[1])):raise ValueError()
                if db.execute('SELECT 1 FROM proposal_operation_outcomes_v1 WHERE user_id=? AND proposal_hash=?',(uid,ident)).fetchone():raise ValueError()
                _write_state(db,uid,body['after'])
                db.execute('INSERT INTO proposal_operation_outcomes_v1 VALUES(?,?,?,?,?,?,?,?,?)',
                    (uid,ident,body['original_state_hash'],body['kind'],body['after']['settings'][0],_canonical(recovered),None,None,body['committed_at']))
                db.execute('INSERT INTO proposal_reconstruction_evidence_v1(sequence,user_id,proposal_hash,payload,payload_sha256) VALUES(?,?,?,?,?)',(sequence,uid,ident,_canonical(body),digest))
                if not _restored(db,saved,body,recovered) or restore_lab._hash(backup_path)!=record['backup_sha256']:raise ValueError()
            except (dest.EvidenceError,ValueError,TypeError,KeyError,commerce.Rejected):raise restore_lab.RecoveryBlocked('Proposal reconstruction precondition differs.') from None
        with closing(restore_lab._connect(database)) as checked,closing(restore_lab._connect(backup_path)) as saved:
            if (restore_lab._hash(backup_path)!=record['backup_sha256'] or checked.execute('PRAGMA integrity_check').fetchone()!=('ok',) or
                not _restored(checked,saved,body,recovered)):raise restore_lab.RecoveryBlocked('Committed proposal verification failed.')
        return {'status':'RECONSTRUCTED','admission':'BLOCKED','authenticity':'ED25519_VERIFIED','tail':'UNKNOWN'}


def main():
    import argparse
    parser=argparse.ArgumentParser(description='Manage private backup-bound proposal reconstruction; never reopens admission.')
    parser.add_argument('action',choices=('enable','export','reconstruct'));parser.add_argument('--database',required=True);parser.add_argument('--reference',required=True);parser.add_argument('--key-directory',required=True)
    parser.add_argument('--backup');parser.add_argument('--evidence');parser.add_argument('--user',type=int);parser.add_argument('--proposal-hash')
    args=parser.parse_args()
    if args.action=='enable':
        if not args.backup:parser.error('enable requires --backup')
        result=enable(args.database,args.backup,args.reference,args.key_directory)
    elif args.action=='export':
        if args.user is None or not args.proposal_hash:parser.error('export requires --user and --proposal-hash')
        result=export(args.database,args.user,args.proposal_hash,args.reference,args.key_directory)
    else:
        if not args.backup or not args.evidence:parser.error('reconstruct requires --backup and --evidence')
        result=reconstruct_fenced(args.database,args.reference,args.evidence,args.backup,args.key_directory)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
