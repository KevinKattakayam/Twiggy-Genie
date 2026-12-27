"""Opt-in Ed25519 authentication for exported cart evidence.

The key directory and protected recovery reference are local operator-controlled
trust roots. This authenticates an observed record; it does not prove evidence
completeness, independent storage, or atomicity with a primary commit. An actor
who can alter the trusted key directory or reference is outside this boundary.
Private keys are never written to the application database or evidence files.
"""
from hashlib import sha256
import argparse
from contextlib import contextmanager
import json
import os
import re
import stat
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from backend import order_evidence_export as destination, restore_lab


class AuthenticationError(destination.EvidenceError):
    pass


def _directory(path, expected=None):
    try:return destination._directory(path,expected)
    except (OSError,destination.EvidenceError):raise AuthenticationError('Evidence key directory unavailable.') from None


def _ancestry(path):
    """Return normalized, no-symlink directory identities, including root."""
    if not isinstance(path,str) or not os.path.isabs(path) or os.path.normpath(path)!=path:
        raise AuthenticationError('Evidence directory path is invalid.')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        info=os.fstat(fd);identities=[(info.st_dev,info.st_ino)]
        for part in path.split('/')[1:]:
            if not part:continue
            nextfd=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=nextfd
            info=os.fstat(fd);identities.append((info.st_dev,info.st_ino))
        return identities
    except OSError:raise AuthenticationError('Evidence directory path is unavailable.') from None
    finally:os.close(fd)


def _isolate(key_directory,evidence_directory,*,key_expected=None,evidence_expected=None):
    """Reject source-tree exposure, directory overlap, aliases and replacements."""
    keyfd,keyinfo=_directory(key_directory,key_expected)
    try:
        try:destfd,destinfo=destination._directory(evidence_directory,evidence_expected)
        except (OSError,destination.EvidenceError):raise AuthenticationError('Evidence destination unavailable.') from None
        try:
            keychain=_ancestry(key_directory);destchain=_ancestry(evidence_directory)
            keyid=(keyinfo.st_dev,keyinfo.st_ino);destid=(destinfo.st_dev,destinfo.st_ino)
            if keychain[-1]!=keyid or destchain[-1]!=destid:
                raise AuthenticationError('Evidence directory identity changed.')
            if keyid in destchain or destid in keychain:
                raise AuthenticationError('Signing keys and evidence must use separate directories.')
            source=os.path.realpath(os.path.join(os.path.dirname(__file__),'..'))
            sourcechain=_ancestry(source);sourceid=sourcechain[-1]
            if sourceid in keychain or keyid in sourcechain:
                raise AuthenticationError('Signing keys must be outside the project source tree.')
            if sourceid in destchain or destid in sourcechain:
                raise AuthenticationError('Authenticated evidence must be outside the project source tree.')
            return keyinfo,destinfo
        finally:os.close(destfd)
    finally:os.close(keyfd)


@contextmanager
def publication_guard(reference,destination_policy):
    """Hold recovery authority while checking isolation and publishing bytes."""
    keydir=os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')
    if not reference:
        if keydir:raise AuthenticationError('Evidence authentication reference unavailable.')
        yield
        return
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);auth=record.get('cart_evidence_auth_v1')
        try:binding=json.loads(destination_policy[5])
        except (TypeError,ValueError):raise AuthenticationError('Recovery binding unavailable.') from None
        if (record['state']!='READY' or not isinstance(binding,dict) or
            (record['deployment'],record['database'],record['epoch'])!=
            (binding.get('deployment'),binding.get('database'),binding.get('epoch'))):
            raise AuthenticationError('Recovery authority changed.')
        if auth is not None:
            _validate_policy(auth)
            _isolate(keydir,destination_policy[1],
                key_expected=(auth['key_directory_device'],auth['key_directory_inode']),
                evidence_expected=(auth['evidence_directory_device'],auth['evidence_directory_inode']))
            if (destination_policy[3],destination_policy[4])!=(auth['evidence_directory_device'],auth['evidence_directory_inode']):
                raise AuthenticationError('Configured evidence destination changed.')
        elif keydir:raise AuthenticationError('Evidence authentication policy unavailable.')
        yield


def _read_key(fd,name):
    try:
        handle=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
        try:
            info=os.fstat(handle)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or
                stat.S_IMODE(info.st_mode)!=0o600 or info.st_size!=32):
                raise AuthenticationError('Evidence key unavailable.')
            result=os.read(handle,33)
            if len(result)!=32:raise AuthenticationError('Evidence key unavailable.')
            return result
        finally:os.close(handle)
    except OSError:raise AuthenticationError('Evidence key unavailable.') from None


def _write_key(fd,name,raw):
    handle=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
    try:
        view=memoryview(raw)
        while view:
            written=os.write(handle,view)
            if written<=0:raise AuthenticationError('Evidence key write failed.')
            view=view[written:]
        os.fsync(handle)
    finally:os.close(handle)


def _new_key(fd):
    key=Ed25519PrivateKey.generate()
    private=key.private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption())
    public=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    kid=sha256(public).hexdigest()
    try:
        _write_key(fd,kid+'.private',private)
        _write_key(fd,kid+'.public',public)
        os.fsync(fd)
    except OSError:raise AuthenticationError('Evidence key creation failed.') from None
    return kid,public.hex()


def configure(reference,key_directory,producer,*,evidence_directory):
    """Enable future signed exports. Existing unsigned anchors stay legacy."""
    if not isinstance(producer,str) or not re.fullmatch('[A-Za-z0-9_.-]{1,80}',producer):
        raise AuthenticationError('Invalid evidence producer identity.')
    info,evidence_info=_isolate(key_directory,evidence_directory)
    fd,_=_directory(key_directory,(info.st_dev,info.st_ino))
    try:
        with restore_lab._lock(reference,True) as ref:
            record=restore_lab._read(ref)
            if record['state']!='READY' or record.get('cart_evidence_auth_v1') is not None:
                raise AuthenticationError('Evidence authentication cannot be enabled.')
            old=record.get('cart_evidence_v1',{})
            if (not isinstance(old,dict) or len(old)>1000 or
                any(not isinstance(x,str) or not re.fullmatch('[0-9a-f]{32}',x) for x in old)):
                raise AuthenticationError('Existing evidence anchors unavailable.')
            kid,public=_new_key(fd)
            record['cart_evidence_auth_v1']={'version':1,'algorithm':'Ed25519','producer':producer,
                'key_directory_device':info.st_dev,'key_directory_inode':info.st_ino,
                'evidence_directory_device':evidence_info.st_dev,'evidence_directory_inode':evidence_info.st_ino,
                'active_key':kid,'public_keys':{kid:public},'legacy_ids':sorted(old),'signatures':{}}
            restore_lab._write(ref,record)
        return {'status':'ENABLED','key_id':kid,'legacy_unsigned':len(old)}
    finally:os.close(fd)


def rotate(reference,key_directory):
    """Change the active signing key while retaining public keys for history."""
    with restore_lab._lock(reference,True) as ref:
        record=restore_lab._read(ref);policy=record.get('cart_evidence_auth_v1')
        if record['state']!='READY':raise AuthenticationError('Evidence key rotation unavailable.')
        _validate_policy(policy)
        fd,_=_directory(key_directory,(policy['key_directory_device'],policy['key_directory_inode']))
        try:
            if len(policy['public_keys'])>=32:raise AuthenticationError('Evidence key history is full.')
            kid,public=_new_key(fd)
            policy['public_keys'][kid]=public;policy['active_key']=kid
            restore_lab._write(ref,record)
        finally:os.close(fd)
    return {'status':'ROTATED','key_id':kid}


def _validate_policy(policy):
    if (not isinstance(policy,dict) or policy.get('version')!=1 or policy.get('algorithm')!='Ed25519'
        or not isinstance(policy.get('producer'),str) or not re.fullmatch('[A-Za-z0-9_.-]{1,80}',policy['producer'])
        or type(policy.get('key_directory_device')) is not int or type(policy.get('key_directory_inode')) is not int
        or type(policy.get('evidence_directory_device')) is not int or type(policy.get('evidence_directory_inode')) is not int
        or not isinstance(policy.get('public_keys'),dict) or not 1<=len(policy['public_keys'])<=32
        or not isinstance(policy.get('legacy_ids'),list) or len(policy['legacy_ids'])>1000
        or not isinstance(policy.get('signatures'),dict) or len(policy['signatures'])>1000):
        raise AuthenticationError('Evidence authentication policy is invalid.')
    for kid,pub in policy['public_keys'].items():
        if not isinstance(kid,str) or not re.fullmatch('[0-9a-f]{64}',kid) or not isinstance(pub,str) or not re.fullmatch('[0-9a-f]{64}',pub) or sha256(bytes.fromhex(pub)).hexdigest()!=kid:
            raise AuthenticationError('Evidence key identity is invalid.')
    if policy.get('active_key') not in policy['public_keys'] or any(not isinstance(x,str) or not re.fullmatch('[0-9a-f]{32}',x) for x in policy['legacy_ids']):
        raise AuthenticationError('Evidence authentication policy is invalid.')


def _message(policy,key_id,evidence_id,digest,stream_id,sequence,binding,backup,*,purpose='twiggy.cart-evidence'):
    if (not re.fullmatch('[0-9a-f]{32}',evidence_id) or not re.fullmatch('[0-9a-f]{64}',digest)
        or not re.fullmatch('[0-9a-f]{32}',stream_id) or type(sequence) is not int or sequence<1
        or not isinstance(binding,dict) or not isinstance(backup,str) or not re.fullmatch('[0-9a-f]{64}',backup)):
        raise AuthenticationError('Evidence authentication inputs are invalid.')
    if purpose not in {'twiggy.cart-evidence','twiggy.cancel-reconstruction','twiggy.placement-reconstruction','twiggy.proposal-reconstruction','twiggy.group-checkout-reconstruction','twiggy.ordered-reconstruction'}:raise AuthenticationError('Invalid evidence purpose.')
    return {'schema_version':1,'purpose':purpose,'algorithm':'Ed25519',
            'producer':policy['producer'],'key_id':key_id,'evidence_id':evidence_id,
            'evidence_sha256':digest,'stream_id':stream_id,'sequence':sequence,
            'recovery_binding':binding,'backup_sha256':backup}


def sign_locked(record,policy,destination_policy,body,sequence,evidence_id,digest,*,purpose='twiggy.cart-evidence'):
    """Publish a signature before anchoring it in the already-locked reference."""
    _validate_policy(policy)
    keydir=os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')
    _isolate(keydir,destination_policy[1],key_expected=(policy['key_directory_device'],policy['key_directory_inode']),
             evidence_expected=(policy['evidence_directory_device'],policy['evidence_directory_inode']))
    if (destination_policy[3],destination_policy[4])!=(policy['evidence_directory_device'],policy['evidence_directory_inode']):
        raise AuthenticationError('Configured evidence destination changed.')
    fd,_=_directory(keydir,(policy['key_directory_device'],policy['key_directory_inode']))
    try:
        previous=policy['signatures'].get(evidence_id)
        kid=previous.get('key_id') if isinstance(previous,dict) else policy['active_key']
        if kid not in policy['public_keys']:raise AuthenticationError('Evidence signing key unavailable.')
        message=_message(policy,kid,evidence_id,digest,destination_policy[0],sequence,
                         body['before']['binding'],body['before']['backup_sha256'],purpose=purpose)
        pub=_read_key(fd,kid+'.public')
        if pub.hex()!=policy['public_keys'][kid]:raise AuthenticationError('Evidence public key changed.')
        filename=evidence_id+'.'+kid+'.signature'
        if previous:
            verify_locked(record,destination_policy,evidence_id,digest,sequence,body,keydir,required=True,purpose=purpose)
            return
        private=_read_key(fd,kid+'.private')
        key=Ed25519PrivateKey.from_private_bytes(private)
        if key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)!=pub:
            raise AuthenticationError('Evidence signing key changed.')
        signature=key.sign(destination._json(message)).hex()
        signed=destination._json({'message':message,'signature':signature})+b'\n'
        destination._write(destination_policy,filename,signed)
        policy['signatures'][evidence_id]={'key_id':kid,'file':filename+'.json'}
    finally:os.close(fd)


def verify_locked(record,destination_policy,evidence_id,digest,sequence,body,key_directory,*,required=False,purpose='twiggy.cart-evidence'):
    """Verify an anchored signature using the separately protected key ring."""
    policy=record.get('cart_evidence_auth_v1')
    if policy is None:
        if required:raise AuthenticationError('Authenticated evidence is required.')
        return 'UNSIGNED'
    _validate_policy(policy)
    entry=policy['signatures'].get(evidence_id)
    if entry is None:
        if not required and evidence_id in policy['legacy_ids']:return 'UNSIGNED_LEGACY'
        raise AuthenticationError('Evidence signature is missing.')
    if not isinstance(entry,dict) or set(entry)!={'key_id','file'}:
        raise AuthenticationError('Evidence signature metadata is invalid.')
    kid=entry['key_id']
    if kid not in policy['public_keys'] or entry['file']!=evidence_id+'.'+kid+'.signature.json':
        raise AuthenticationError('Evidence signature metadata is invalid.')
    keyfd,_=_directory(key_directory,(policy['key_directory_device'],policy['key_directory_inode']))
    try:pub=_read_key(keyfd,kid+'.public')
    finally:os.close(keyfd)
    if pub.hex()!=policy['public_keys'][kid]:raise AuthenticationError('Evidence public key changed.')
    directory=destination_policy[1];fd,_=destination._directory(directory,(destination_policy[3],destination_policy[4]))
    try:
        envelope=json.loads(destination._read(fd,entry['file']))
    except (OSError,ValueError,TypeError):raise AuthenticationError('Evidence signature unavailable.') from None
    finally:os.close(fd)
    message=_message(policy,kid,evidence_id,digest,destination_policy[0],sequence,
                     body['before']['binding'],body['before']['backup_sha256'],purpose=purpose)
    try:
        if (not isinstance(envelope,dict) or set(envelope)!={'message','signature'} or envelope['message']!=message
            or not isinstance(envelope['signature'],str) or not re.fullmatch('[0-9a-f]{128}',envelope['signature'])):
            raise ValueError()
        Ed25519PublicKey.from_public_bytes(pub).verify(bytes.fromhex(envelope['signature']),destination._json(message))
    except (ValueError,InvalidSignature):raise AuthenticationError('Evidence signature verification failed.') from None
    return 'ED25519_VERIFIED'


def main():
    parser=argparse.ArgumentParser(description='Manage and inspect local authenticated recovery evidence')
    parser.add_argument('action',choices=('enable','rotate','verify-order'))
    parser.add_argument('--reference',required=True);parser.add_argument('--key-directory',required=True)
    parser.add_argument('--producer');parser.add_argument('--evidence-directory');parser.add_argument('--event-id')
    args=parser.parse_args()
    if args.action=='enable':
        if not args.producer or not args.evidence_directory or args.event_id:parser.error('enable requires --producer and --evidence-directory')
        value=configure(args.reference,args.key_directory,args.producer,evidence_directory=args.evidence_directory)
    elif args.action=='rotate':
        if args.producer or args.evidence_directory or args.event_id:parser.error('rotate does not accept evidence options')
        value=rotate(args.reference,args.key_directory)
    else:
        if args.producer or not args.evidence_directory or not args.event_id:
            parser.error('verify-order requires --evidence-directory and --event-id')
        value=inspect_order_reference(args.reference,args.evidence_directory,args.event_id,args.key_directory)
    print(json.dumps(value,sort_keys=True))


def _order_message(auth,kid,policy,envelope,event_id,digest):
    """Only a minimal committed-event reference; no order snapshot or PII."""
    body=envelope.get('body') if isinstance(envelope,dict) else None
    event=body.get('event') if isinstance(body,dict) else None
    if (not isinstance(body,dict) or set(body)!={'schema_version','stream_id','declared_failure_domain','recovery_binding','event'}
        or body.get('schema_version')!=1 or not isinstance(event,dict)
        or set(event)!={'event_id','order_id','sequence','kind','schema_version','created_at'}
        or event.get('schema_version')!=1 or event.get('event_id')!=event_id
        or not isinstance(event.get('order_id'),str) or not 1<=len(event['order_id'])<=120
        or body.get('stream_id')!=policy[0] or envelope.get('sha256')!=digest
        or sha256(destination._json(body)).hexdigest()!=digest
        or (event.get('sequence'),event.get('kind')) not in ((1,'PLACED'),(2,'CANCELLED'))):
        raise AuthenticationError('Order evidence is invalid.')
    return {'schema_version':1,'purpose':'twiggy.order-event','algorithm':'Ed25519',
            'producer':auth['producer'],'key_id':kid,'event_id':event_id,
            'order_id':event['order_id'],'event_kind':event['kind'],'event_sequence':event['sequence'],
            'evidence_sha256':digest,'stream_id':policy[0],'recovery_binding':body['recovery_binding']}


def sign_order_locked(record,auth,policy,event_id,digest,envelope):
    """Authenticate an already-committed minimal order event under reference lock."""
    _validate_policy(auth)
    signatures=auth.setdefault('order_signatures',{})
    if not isinstance(signatures,dict) or (len(signatures)>=1000 and event_id not in signatures):
        raise AuthenticationError('Order evidence signature capacity exhausted.')
    previous=signatures.get(event_id)
    kid=previous.get('key_id') if isinstance(previous,dict) else auth['active_key']
    if kid not in auth['public_keys']:raise AuthenticationError('Order evidence key unavailable.')
    message=_order_message(auth,kid,policy,envelope,event_id,digest)
    keydir=os.environ.get('TWIGGY_EVIDENCE_KEY_DIRECTORY')
    _isolate(keydir,policy[1],key_expected=(auth['key_directory_device'],auth['key_directory_inode']),
             evidence_expected=(auth['evidence_directory_device'],auth['evidence_directory_inode']))
    if (policy[3],policy[4])!=(auth['evidence_directory_device'],auth['evidence_directory_inode']):
        raise AuthenticationError('Configured evidence destination changed.')
    fd,_=_directory(keydir,(auth['key_directory_device'],auth['key_directory_inode']))
    try:
        public=_read_key(fd,kid+'.public')
        if public.hex()!=auth['public_keys'][kid]:raise AuthenticationError('Evidence public key changed.')
        filename=event_id+'.'+kid+'.order-signature'
        if previous:
            verify_order_locked(record,policy,event_id,digest,envelope,keydir,required=True)
            return
        private=_read_key(fd,kid+'.private');key=Ed25519PrivateKey.from_private_bytes(private)
        if key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)!=public:
            raise AuthenticationError('Order evidence key changed.')
        signature=key.sign(destination._json(message)).hex()
        destination._write(policy,filename,destination._json({'message':message,'signature':signature})+b'\n')
        signatures[event_id]={'key_id':kid,'file':filename+'.json','evidence_sha256':digest,
                              'stream_id':policy[0],'destination_device':policy[3],'destination_inode':policy[4]}
    finally:os.close(fd)


def verify_order_locked(record,policy,event_id,digest,envelope,key_directory,*,required=False):
    """Verify an order-event reference; never infer merchant or delivery effects."""
    auth=record.get('cart_evidence_auth_v1')
    if auth is None:
        if required:raise AuthenticationError('Authenticated order evidence is required.')
        return 'UNSIGNED'
    _validate_policy(auth)
    signatures=auth.get('order_signatures',{})
    if not isinstance(signatures,dict):raise AuthenticationError('Order evidence signatures are invalid.')
    entry=signatures.get(event_id)
    if not isinstance(entry,dict) or set(entry)!={'key_id','file','evidence_sha256','stream_id','destination_device','destination_inode'}:
        raise AuthenticationError('Order evidence signature unavailable.')
    kid=entry['key_id']
    if (not isinstance(kid,str) or kid not in auth['public_keys'] or entry['file']!=event_id+'.'+kid+'.order-signature.json'
        or entry['evidence_sha256']!=digest or entry['stream_id']!=policy[0]
        or (entry['destination_device'],entry['destination_inode'])!=(policy[3],policy[4])):
        raise AuthenticationError('Order evidence signature conflicts.')
    keyfd,_=_directory(key_directory,(auth['key_directory_device'],auth['key_directory_inode']))
    try:public=_read_key(keyfd,kid+'.public')
    finally:os.close(keyfd)
    if public.hex()!=auth['public_keys'][kid]:raise AuthenticationError('Evidence public key changed.')
    try:
        fd,_=destination._directory(policy[1],(policy[3],policy[4]))
        try:signed=json.loads(destination._read(fd,entry['file']))
        finally:os.close(fd)
        message=_order_message(auth,kid,policy,envelope,event_id,digest)
        if (not isinstance(signed,dict) or set(signed)!={'message','signature'} or signed['message']!=message
            or not isinstance(signed['signature'],str) or not re.fullmatch('[0-9a-f]{128}',signed['signature'])):
            raise ValueError()
        Ed25519PublicKey.from_public_bytes(public).verify(bytes.fromhex(signed['signature']),destination._json(message))
    except (OSError,ValueError,TypeError,KeyError,InvalidSignature,destination.EvidenceError):
        raise AuthenticationError('Order evidence signature verification failed.') from None
    return 'ED25519_VERIFIED'


def inspect_order_reference(reference,directory,event_id,key_directory):
    """Read authenticated local event evidence without accessing the primary."""
    if not isinstance(event_id,str) or not re.fullmatch('[0-9a-f]{32}',event_id):
        raise AuthenticationError('Order evidence identity is invalid.')
    with restore_lab._lock(reference,False) as ref:
        record=restore_lab._read(ref);auth=record.get('cart_evidence_auth_v1')
        _validate_policy(auth)
        signatures=auth.get('order_signatures',{})
        entry=signatures.get(event_id) if isinstance(signatures,dict) else None
        if not isinstance(entry,dict):raise AuthenticationError('Order evidence signature unavailable.')
        device=entry.get('destination_device');inode=entry.get('destination_inode');stream=entry.get('stream_id')
        if type(device) is not int or type(inode) is not int or not isinstance(stream,str) or not re.fullmatch('[0-9a-f]{32}',stream):
            raise AuthenticationError('Order evidence reference is invalid.')
        try:
            fd,_=destination._directory(directory,(device,inode))
            try:envelope=json.loads(destination._read(fd,event_id+'.json'))
            finally:os.close(fd)
            body=envelope['body'];binding=body['recovery_binding'];digest=envelope['sha256']
            if (set(envelope)!={'body','sha256','authenticity'} or envelope['authenticity']!='UNSIGNED'
                or not isinstance(binding,dict) or (binding.get('deployment'),binding.get('database'))!=(record['deployment'],record['database'])
                or type(binding.get('epoch')) is not int or binding['epoch']>record['epoch']):
                raise ValueError()
            policy=(stream,directory,None,device,inode,json.dumps(binding,sort_keys=True,separators=(',',':')))
            verify_order_locked(record,policy,event_id,digest,envelope,key_directory,required=True)
        except (OSError,ValueError,TypeError,KeyError,destination.EvidenceError):
            raise AuthenticationError('Order evidence unavailable or invalid.') from None
        return {'status':'ED25519_VERIFIED','event_id':event_id,'event_kind':body['event']['kind'],
                'scope':'LOCAL_COMMITTED_EVENT_REFERENCE_ONLY','completeness':'UNKNOWN',
                'external_merchant_effect':'UNKNOWN','authorization':'NOT_GRANTED'}


if __name__=='__main__':main()
