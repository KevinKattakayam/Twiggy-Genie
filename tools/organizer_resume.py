"""One-shot continuation selection from a finalized private organizer bundle.

Only explicit unattempted records are eligible. A claimed bundle cannot be
used a second time; an in-progress or missing record is never inferred safe.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

from evals.organizer_discovery import load_cases


def reserve(prior, private, expected, archive, limit):
    prior, private = Path(prior).resolve(strict=True), Path(private).resolve(strict=True)
    if not prior.is_relative_to(private) or prior == private or prior.stat().st_uid != os.getuid() or prior.stat().st_mode & 0o077:
        raise ValueError('Prior evidence must be an owner-only private bundle.')
    def read(name):
        path=prior/name
        if path.is_symlink() or not path.is_file(): raise ValueError('Prior evidence is missing or unsafe.')
        return path.read_bytes()
    if read('source-manifest-sha256.txt').decode().strip() != expected:
        raise ValueError('Prior source fingerprint differs.')
    if read('source-after.exit').decode().strip() != '0' or read('source-after-sha256.txt').decode().strip() != expected:
        raise ValueError('Prior source integrity was not verified after execution.')
    archive_digest=hashlib.sha256(Path(archive).read_bytes()).hexdigest()
    if read('archive-sha256.txt').decode().strip() != archive_digest:
        raise ValueError('Prior organizer archive differs.')
    if read('archive-after-sha256.txt').decode().strip() != archive_digest:
        raise ValueError('Prior organizer archive integrity was not verified after execution.')
    if read('configured-model.txt').decode().strip() != 'openai/gpt-oss-120b':
        raise ValueError('Prior model differs.')
    if not read('runner.exit').decode().strip().isdigit():
        raise ValueError('Prior runner was not finalized.')
    raw=read('results.json'); summary=json.loads(raw)
    cases=load_cases(archive); by_id={c['id']:c for c in cases}
    if summary.get('provider') != 'groq' or summary.get('supplied') != len(cases) or len(by_id) != len(cases):
        raise ValueError('Prior evaluation metadata is inconsistent.')
    seen=set(); selected=[]
    rows=summary.get('cases')
    if not isinstance(rows,list): raise ValueError('Prior outcomes are missing.')
    for row in rows:
        if not isinstance(row,dict) or type(row.get('intent_id')) is not int or row['intent_id'] in seen or row['intent_id'] not in by_id:
            raise ValueError('Duplicate or invalid prior intent identity.')
        identity=row['intent_id']; seen.add(identity)
        expected_text=hashlib.sha256(' '.join(by_id[identity]['text'].casefold().split()).encode()).hexdigest()
        if row.get('request_text_sha256') != expected_text: raise ValueError('Prior intent fingerprint differs.')
        safe=(row.get('status') == 'not_attempted' and row.get('reasons') == ['not_dispatched']) or (
            row.get('status') == 'blocked' and row.get('reasons') == ['stopped_after_provider_failure'])
        if safe and row.get('execution_attempted') is False: selected.append(identity)
    selected=selected[:limit]
    if not selected: raise ValueError('No explicitly unattempted cases are available.')
    claims=private/'organizer-continuation-claims'
    claims.mkdir(mode=0o700,exist_ok=True)
    if claims.is_symlink() or claims.stat().st_uid != os.getuid() or claims.stat().st_mode & 0o077:
        raise ValueError('Continuation claim directory is unsafe.')
    # O_EXCL prevents the same finalized evidence from being used twice, even
    # concurrently or through a copied bundle. Once claimed, failures remain
    # conservative; use the new finalized bundle for a subsequent continuation.
    marker=claims/(hashlib.sha256(raw).hexdigest()+'.json')
    fd=os.open(marker,os.O_CREAT | os.O_EXCL | os.O_WRONLY,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as out:
        json.dump({'source':expected,'archive':archive_digest,'ids':selected},out)
        out.flush(); os.fsync(out.fileno())
    directory=os.open(claims,os.O_RDONLY | getattr(os,'O_DIRECTORY',0))
    try: os.fsync(directory)
    finally: os.close(directory)
    return selected


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('prior'); parser.add_argument('private'); parser.add_argument('source')
    parser.add_argument('archive'); parser.add_argument('limit',type=int)
    args=parser.parse_args()
    if not 1 <= args.limit <= 40: parser.error('Invalid case limit.')
    try: selected=reserve(args.prior,args.private,args.source,args.archive,args.limit)
    except (OSError,ValueError,UnicodeError,json.JSONDecodeError) as error:
        parser.exit(2,'Continuation refused: '+str(error)+'\n')
    print(','.join(str(i) for i in selected))


if __name__ == '__main__': main()
