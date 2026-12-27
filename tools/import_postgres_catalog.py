"""Import an explicitly mapped private JSON/CSV catalog into PostgreSQL.

The configured PostgreSQL recovery epoch must be READY. Replacing a catalog
requires the exact current source and revision; pending previews become stale.
No source records or database credentials are printed or written to a file.
"""
import argparse
import hashlib
import json
from pathlib import Path
import secrets

from backend.catalog import mapped_records, parse_csv_pair, validate_canonical
from backend import postgres_app_storage as storage
from backend.postgres_workflow_pilot import connection, transaction, StorageUnavailable


def install(candidate, digest, *, expected_source=None, expected_revision=None):
    source=candidate.get('source'); policy=candidate.get('availability_policy')
    restaurants=candidate.get('restaurants')
    if (not isinstance(source,str) or not source.strip() or len(source)>120 or
        source=='synthetic-development-only' or policy not in ('strict','listed') or
        not isinstance(restaurants,list) or not restaurants or
        not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest)):
        raise ValueError('Invalid catalog import')
    if (expected_source is None)!=(expected_revision is None):
        raise ValueError('Both expected source and revision are required for replacement')
    if expected_source is not None and (not isinstance(expected_source,str) or not expected_source.strip() or
        len(expected_source)>120 or type(expected_revision) is not int or expected_revision<1):
        raise ValueError('Invalid expected catalog identity')
    dsn,epoch=storage._settings()
    with connection(dsn) as db,transaction(db):
        db.static('SELECT pg_advisory_xact_lock(71423,1)')
        for migration in sorted(Path(storage.__file__).with_name('postgres_migrations').glob('*.sql')):
            db.static(migration.read_text())
        db.params("INSERT INTO twiggy_app_v1.recovery(singleton,epoch,state) VALUES(TRUE,$1,'READY') ON CONFLICT DO NOTHING",(epoch,))
        storage._guard(db,epoch)
        rows=db.static('SELECT generation,revision,source FROM twiggy_app_v1.catalog WHERE singleton=TRUE FOR UPDATE')
        if rows:
            generation,revision,old_source=rows[0]; revision=int(revision)
            if (old_source,revision)!=(expected_source,expected_revision):
                raise StorageUnavailable('Catalog identity changed; inspect and review before replacing')
            revision+=1
            db.params('UPDATE twiggy_app_v1.catalog SET revision=$1,source=$2,restaurants=$3::jsonb WHERE singleton=TRUE',
                      (revision,source,storage._json(restaurants)))
        else:
            if expected_revision is not None:raise StorageUnavailable('Expected catalog is absent')
            generation=secrets.token_hex(16);revision=1
            db.params('INSERT INTO twiggy_app_v1.catalog(singleton,generation,revision,source,restaurants) VALUES(TRUE,$1,$2,$3,$4::jsonb)',
                      (generation,revision,source,storage._json(restaurants)))
        db.params('''INSERT INTO twiggy_app_v1.catalog_provenance_v1(singleton,generation,revision,source_sha256,availability_policy)
            VALUES(TRUE,$1,$2,$3,$4) ON CONFLICT(singleton) DO UPDATE SET generation=EXCLUDED.generation,
            revision=EXCLUDED.revision,source_sha256=EXCLUDED.source_sha256,availability_policy=EXCLUDED.availability_policy''',
            (generation,revision,digest,policy))
        db.params('''INSERT INTO twiggy_app_v1.catalog_provenance_history_v1(generation,revision,source,source_sha256,availability_policy)
            VALUES($1,$2,$3,$4,$5)''',(generation,revision,source,digest,policy))
    return {'source':source,'generation':generation,'revision':revision,'source_sha256':digest,'availability_policy':policy}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--format',choices=('json','csv'),required=True)
    parser.add_argument('--mapping',type=Path,required=True)
    parser.add_argument('--restaurants',type=Path,required=True)
    parser.add_argument('--dishes',type=Path,required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--availability',choices=('strict','listed'),default='strict')
    parser.add_argument('--expected-source')
    parser.add_argument('--expected-revision',type=int)
    a=parser.parse_args()
    mapping=json.loads(a.mapping.read_text(encoding='utf-8'))
    if a.format=='json':
        raw={'restaurants':json.loads(a.restaurants.read_text(encoding='utf-8')),'dishes':json.loads(a.dishes.read_text(encoding='utf-8'))}
    else:raw=parse_csv_pair(a.restaurants,a.dishes)
    candidate,report=validate_canonical(mapped_records(raw,mapping),source=a.source,availability_policy=a.availability)
    h=hashlib.sha256()
    for path in (a.mapping,a.restaurants,a.dishes):
        data=path.read_bytes();h.update(len(data).to_bytes(8,'big'));h.update(data)
    identity=install(candidate,h.hexdigest(),expected_source=a.expected_source,expected_revision=a.expected_revision)
    # Only aggregate diagnostics are written to the terminal.
    print(json.dumps({'catalog':identity,'audit':report},ensure_ascii=False))


if __name__=='__main__':main()
