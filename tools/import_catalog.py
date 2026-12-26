"""Import an explicitly mapped JSON or CSV catalog into a new private DB."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from contextlib import closing

from backend.catalog import mapped_records, parse_csv_pair, validate_canonical


def _database(path, catalog, source, digest):
    from backend.dev_api import initialize, connect
    from backend import commerce, recovery, accounts
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        initialize(path)
        with closing(connect(path)) as db, db:
            db.execute('CREATE TABLE cart_items (user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(user_id,dish_id))')
        commerce.setup(path, catalog['restaurants'], source=source)
        recovery.setup(path); accounts.migration(path)
        with closing(connect(path)) as db, db:
            db.execute('CREATE TABLE catalog_provenance (source TEXT NOT NULL, archive_sha256 TEXT NOT NULL, availability_policy TEXT NOT NULL)')
            db.execute('INSERT INTO catalog_provenance VALUES (?,?,?)', (source, digest, catalog['availability_policy']))
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--format', choices=('json','csv'), required=True)
    p.add_argument('--mapping', type=Path, required=True, help='Explicit source-to-canonical mapping JSON')
    p.add_argument('--restaurants', type=Path, required=True)
    p.add_argument('--dishes', type=Path, required=True, help='JSON source file or CSV dishes file')
    p.add_argument('--source', required=True)
    p.add_argument('--availability', choices=('strict','listed'), default='strict')
    p.add_argument('--audit', type=Path, required=True)
    p.add_argument('--database', type=Path, required=True)
    a = p.parse_args()
    mapping = json.loads(a.mapping.read_text())
    if a.format == 'json':
        raw = {'restaurants':json.loads(a.restaurants.read_text()), 'dishes':json.loads(a.dishes.read_text())}
    else:
        raw = parse_csv_pair(a.restaurants, a.dishes)
    normalized = mapped_records(raw, mapping)
    candidate, report = validate_canonical(normalized, source=a.source, availability_policy=a.availability)
    digest = hashlib.sha256(a.restaurants.read_bytes() + a.dishes.read_bytes() + a.mapping.read_bytes()).hexdigest()
    candidate['source_sha256'] = digest
    report['source'] = a.source
    report['availability_policy'] = a.availability
    report['source_sha256'] = digest
    fd = os.open(a.audit, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd,'w') as out: json.dump({'catalog':candidate, 'audit':report}, out, ensure_ascii=False, indent=2)
    _database(str(a.database), candidate, a.source, digest)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
