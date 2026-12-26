"""Durable catalog-wide mutation ledger for the SQLite catalog row.

History begins at installation; it cannot reconstruct earlier mutations. The
ledger stores classifications rather than full copies of the catalog. SQLite
triggers keep changes and evidence in the same transaction, including updates
made by other connections. A text-identical write is a no-op; differently
serialized JSON conservatively counts as a change.
"""


def setup(db):
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    db.execute('''CREATE TABLE IF NOT EXISTS catalog_revision_state (
        id INTEGER PRIMARY KEY CHECK(id=1), generation TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision >= 0))''')
    db.execute('''CREATE TABLE IF NOT EXISTS catalog_revision_history (
        generation TEXT NOT NULL, revision INTEGER NOT NULL,
        previous_revision INTEGER, changed_at TEXT NOT NULL,
        entity TEXT NOT NULL, category TEXT NOT NULL, mutation TEXT NOT NULL,
        source TEXT, PRIMARY KEY(generation, revision))''')
    # Existing catalogs acquire a fresh generation; no claim is made about
    # changes before this migration. The baseline is part of the same commit.
    db.execute('''INSERT OR IGNORE INTO catalog_revision_state
        SELECT 1, lower(hex(randomblob(16))), 0
        WHERE EXISTS(SELECT 1 FROM development_catalog WHERE id=1)''')
    if db.execute('SELECT changes()').fetchone()[0] == 1:
        db.execute('''INSERT INTO catalog_revision_history
            SELECT generation, revision, NULL, strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                   'catalog', 'baseline', 'migration_or_initialization',
                   (SELECT source FROM development_catalog WHERE id=1)
            FROM catalog_revision_state WHERE id=1''')
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_change_evidence (
        generation TEXT NOT NULL, revision INTEGER NOT NULL,
        completeness TEXT NOT NULL CHECK(completeness IN ('incomplete','complete')),
        detail_count INTEGER, detail_digest TEXT,
        PRIMARY KEY(generation,revision))""")
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_change_detail (
        generation TEXT NOT NULL, revision INTEGER NOT NULL,
        entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, category TEXT NOT NULL,
        PRIMARY KEY(generation,revision,entity_type,entity_id,category),
        FOREIGN KEY(generation,revision) REFERENCES catalog_change_evidence(generation,revision))""")
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_evidence_retention (
        generation TEXT PRIMARY KEY, earliest_revision INTEGER NOT NULL CHECK(earliest_revision >= 1))""")
    db.execute("""INSERT OR IGNORE INTO catalog_evidence_retention(generation,earliest_revision)
        SELECT generation,1 FROM catalog_revision_state WHERE id=1""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS catalog_evidence_generation_insert
        AFTER INSERT ON catalog_revision_history WHEN NEW.revision=0 BEGIN
          INSERT OR IGNORE INTO catalog_evidence_retention VALUES(NEW.generation,1);
        END""")
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_history_retention (
        generation TEXT PRIMARY KEY, earliest_revision INTEGER NOT NULL CHECK(earliest_revision >= 0))""")
    db.execute("""INSERT OR IGNORE INTO catalog_history_retention(generation,earliest_revision)
        SELECT generation,0 FROM catalog_revision_state WHERE id=1""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS catalog_history_generation_insert
        AFTER INSERT ON catalog_revision_history WHEN NEW.revision=0 BEGIN
          INSERT OR IGNORE INTO catalog_history_retention VALUES(NEW.generation,0);
        END""")
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_history_policy (
        id INTEGER PRIMARY KEY CHECK(id=1), max_revisions INTEGER CHECK(max_revisions IS NULL OR max_revisions BETWEEN 1 AND 1000000))""")
    db.execute('INSERT OR IGNORE INTO catalog_history_policy(id,max_revisions) VALUES(1,NULL)')
    db.execute("""CREATE TRIGGER IF NOT EXISTS catalog_history_bound_insert
        AFTER INSERT ON catalog_revision_history
        WHEN (SELECT max_revisions FROM catalog_history_policy WHERE id=1) IS NOT NULL BEGIN
          INSERT OR IGNORE INTO catalog_history_retention VALUES(NEW.generation,0);
          INSERT OR IGNORE INTO catalog_evidence_retention VALUES(NEW.generation,1);
          UPDATE catalog_history_retention SET earliest_revision=max(earliest_revision,
            max(0,NEW.revision+1-(SELECT max_revisions FROM catalog_history_policy WHERE id=1)))
            WHERE generation=NEW.generation;
          UPDATE catalog_evidence_retention SET earliest_revision=max(earliest_revision,
            max(1,(SELECT earliest_revision FROM catalog_history_retention WHERE generation=NEW.generation)))
            WHERE generation=NEW.generation;
          DELETE FROM catalog_change_detail WHERE generation<>NEW.generation OR
            (generation=NEW.generation AND revision<(SELECT earliest_revision FROM catalog_history_retention WHERE generation=NEW.generation));
          DELETE FROM catalog_change_evidence WHERE generation<>NEW.generation OR
            (generation=NEW.generation AND revision<(SELECT earliest_revision FROM catalog_history_retention WHERE generation=NEW.generation));
          DELETE FROM catalog_revision_history WHERE generation<>NEW.generation OR
            (generation=NEW.generation AND revision<(SELECT earliest_revision FROM catalog_history_retention WHERE generation=NEW.generation));
          DELETE FROM catalog_evidence_retention WHERE generation<>NEW.generation;
          DELETE FROM catalog_history_retention WHERE generation<>NEW.generation;
        END""")
    # All history entries start incomplete. Only the transactional, supported
    # classifier below may mark one complete, after writing all its details.
    db.execute("""CREATE TRIGGER IF NOT EXISTS catalog_change_history_insert
        AFTER INSERT ON catalog_revision_history BEGIN
          INSERT INTO catalog_change_evidence(generation,revision,completeness)
          VALUES(NEW.generation,NEW.revision,'incomplete');
        END""")
    db.execute('''CREATE TRIGGER IF NOT EXISTS catalog_revision_update
        AFTER UPDATE OF restaurants, source ON development_catalog
        WHEN OLD.restaurants IS NOT NEW.restaurants OR OLD.source IS NOT NEW.source
        BEGIN
          UPDATE catalog_revision_state SET revision=revision+1 WHERE id=1;
          INSERT INTO catalog_revision_history
            SELECT generation, revision, revision-1,
              strftime('%Y-%m-%dT%H:%M:%fZ','now'), 'catalog',
              CASE WHEN OLD.restaurants IS NOT NEW.restaurants THEN 'catalog_facts'
                   ELSE 'provenance' END, 'update', NEW.source
            FROM catalog_revision_state WHERE id=1;
          SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT,'catalog revision unavailable') END;
        END''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS catalog_revision_delete
        AFTER DELETE ON development_catalog BEGIN
          UPDATE catalog_revision_state SET revision=revision+1 WHERE id=1;
          INSERT INTO catalog_revision_history
            SELECT generation, revision, revision-1,
              strftime('%Y-%m-%dT%H:%M:%fZ','now'), 'catalog', 'catalog_replacement', 'delete', OLD.source
            FROM catalog_revision_state WHERE id=1;
          SELECT CASE WHEN changes() != 1 THEN RAISE(ABORT,'catalog revision unavailable') END;
        END''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS catalog_revision_insert
        AFTER INSERT ON development_catalog BEGIN
          INSERT INTO catalog_revision_state(id,generation,revision)
            VALUES(1,lower(hex(randomblob(16))),0)
            ON CONFLICT(id) DO UPDATE SET generation=excluded.generation, revision=0;
          INSERT INTO catalog_revision_history VALUES
            ((SELECT generation FROM catalog_revision_state WHERE id=1),0,NULL,
              strftime('%Y-%m-%dT%H:%M:%fZ','now'),'catalog','baseline','replacement',NEW.source);
        END''')


def current(db):
    """Return a complete, well-formed current binding or None; never repair it."""
    import re
    import sqlite3
    try:
        row = db.execute('SELECT generation,revision FROM catalog_revision_state WHERE id=1').fetchone()
        if (not row or not isinstance(row[0], str) or not re.fullmatch(r'[0-9a-f]{32}', row[0])
                or type(row[1]) is not int or row[1] < 0
                or not db.execute('SELECT 1 FROM development_catalog WHERE id=1').fetchone()):
            return None
        history = db.execute("""SELECT count(*),min(revision),max(revision),
            sum(CASE WHEN (revision=0 AND previous_revision IS NULL) OR
                (revision>0 AND previous_revision=revision-1) THEN 0 ELSE 1 END)
            FROM catalog_revision_history WHERE generation=?""", (row[0],)).fetchone()
        floor=db.execute('SELECT earliest_revision FROM catalog_history_retention WHERE generation=?',(row[0],)).fetchone()
        if not floor or type(floor[0]) is not int or not 0<=floor[0]<=row[1]:
            return None
        if history != (row[1] - floor[0] + 1, floor[0], row[1], 0):
            return None
        triggers = db.execute("SELECT count(*) FROM sqlite_master WHERE type='trigger' AND name IN ('catalog_revision_update','catalog_revision_delete','catalog_revision_insert') AND tbl_name='development_catalog'").fetchone()[0]
        if triggers != 3:
            return None
        return {'generation': row[0], 'revision': row[1]}
    except (sqlite3.DatabaseError, TypeError, ValueError):
        return None


MAX_DETAILS = 1024


def _encoded(value):
    import json
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def _index(restaurants):
    """Index an unambiguous catalog. Unknown structures cannot establish completeness."""
    if not isinstance(restaurants, list):
        raise ValueError('Invalid catalog')
    indexed = {'restaurant': {}, 'dish': {}}
    orders = {'restaurants': [], 'dishes': {}}
    for restaurant in restaurants:
        if not isinstance(restaurant, dict) or not isinstance(restaurant.get('id'), str) or not restaurant['id']:
            raise ValueError('Invalid restaurant identity')
        rid = restaurant['id']
        if rid in indexed['restaurant'] or not isinstance(restaurant.get('dishes'), list):
            raise ValueError('Ambiguous restaurant')
        indexed['restaurant'][rid] = {key:value for key,value in restaurant.items() if key != 'dishes'}
        orders['restaurants'].append(rid)
        orders['dishes'][rid] = []
        for dish in restaurant['dishes']:
            if not isinstance(dish, dict) or not isinstance(dish.get('id'), str) or not dish['id'] or dish['id'] in indexed['dish']:
                raise ValueError('Ambiguous dish')
            indexed['dish'][dish['id']] = {'parent_restaurant':rid, **{'dish:'+key:value for key,value in dish.items()}}
            orders['dishes'][rid].append(dish['id'])
    _encoded([indexed,orders])
    return indexed, orders


def classify(before, after):
    """Return bounded entity/field changes, or None for incomplete evidence.

    JSON object order is ignored; array order and exact typed values matter.
    No fact values are retained in the resulting evidence.
    """
    try:
        old, old_order = _index(before)
        new, new_order = _index(after)
        details = set()
        for kind in ('restaurant', 'dish'):
            for identity in old[kind].keys() | new[kind].keys():
                if identity not in old[kind] or identity not in new[kind]:
                    details.add((kind,identity,'added' if identity in new[kind] else 'removed'))
                    continue
                prior, later = old[kind][identity], new[kind][identity]
                for field in prior.keys() | later.keys():
                    if field not in prior or field not in later or _encoded(prior[field]) != _encoded(later[field]):
                        details.add((kind,identity,'field:'+field))
        if old_order != new_order:
            details.add(('catalog','*','candidate_order'))
        if len(details) > MAX_DETAILS:
            return None
        return sorted(details)
    except (TypeError, ValueError, OverflowError):
        return None


def _digest(details):
    from hashlib import sha256
    return sha256(_encoded(details).encode()).hexdigest()


def _replace_catalog(db, restaurants):
    """Update the authoritative row in the caller's existing write transaction.

    This is not an authorization endpoint. Unclassifiable inputs remain marked
    incomplete; all fact and evidence writes commit or roll back together.
    """
    import json
    if not db.in_transaction:
        raise ValueError('An explicit transaction is required')
    before_binding = current(db)
    if before_binding is None:
        raise ValueError('Catalog revision evidence unavailable')
    row = db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()
    try:
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate JSON key')
                result[key] = value
            return result
        prior = json.loads(row[0], object_pairs_hook=unique_pairs)
        details = classify(prior, restaurants)
    except (ValueError, TypeError):
        details = None
    encoded = _encoded(restaurants)
    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1', (encoded,))
    after = current(db)
    if after is None:
        raise ValueError('Catalog revision evidence unavailable')
    if after == before_binding:
        return {'binding':after, 'completeness':'unchanged', 'details':[]}
    if after['generation'] != before_binding['generation'] or after['revision'] != before_binding['revision']+1:
        raise ValueError('Unexpected catalog revision')
    if details is None:
        return {'binding':after, 'completeness':'incomplete', 'details':None}
    rows = [(after['generation'],after['revision'],*detail) for detail in details]
    db.executemany('INSERT INTO catalog_change_detail VALUES(?,?,?,?,?)', rows)
    cursor = db.execute("""UPDATE catalog_change_evidence SET completeness='complete', detail_count=?, detail_digest=?
        WHERE generation=? AND revision=? AND completeness='incomplete'""",
        (len(details),_digest(details),after['generation'],after['revision']))
    if cursor.rowcount != 1:
        raise ValueError('Catalog change evidence unavailable')
    return {'binding':after, 'completeness':'complete', 'details':details}


def replace_catalog(db, restaurants):
    """Atomically update catalog and evidence inside an existing transaction."""
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    if not db.in_transaction:
        raise ValueError('An explicit transaction is required')
    db.execute('SAVEPOINT catalog_evidence_write')
    try:
        result = _replace_catalog(db, restaurants)
    except BaseException:
        db.execute('ROLLBACK TO catalog_evidence_write')
        db.execute('RELEASE catalog_evidence_write')
        raise
    db.execute('RELEASE catalog_evidence_write')
    return result


def changes_between(db, before, after):
    """Read complete, contiguous evidence; return None on any uncertainty."""
    import sqlite3
    try:
        if (not isinstance(before,dict) or not isinstance(after,dict)
                or before.get('generation') != after.get('generation')
                or type(before.get('revision')) is not int or type(after.get('revision')) is not int
                or before['revision'] < 0 or after['revision'] < before['revision']
                or current(db) != after):
            return None
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='catalog_change_history_insert' AND tbl_name='catalog_revision_history'").fetchone():
            return None
        history_floor=db.execute('SELECT earliest_revision FROM catalog_history_retention WHERE generation=?',(after['generation'],)).fetchone()
        if not history_floor or type(history_floor[0]) is not int or before['revision']+1 < history_floor[0]:return None
        floor=db.execute('SELECT earliest_revision FROM catalog_evidence_retention WHERE generation=?',(after['generation'],)).fetchone()
        if not floor or type(floor[0]) is not int or floor[0]<1 or floor[0]>after['revision']+1:
            return None
        if before['revision']+1 < floor[0]: return None
        result=[]
        for revision in range(before['revision']+1, after['revision']+1):
            marker = db.execute('SELECT completeness,detail_count,detail_digest FROM catalog_change_evidence WHERE generation=? AND revision=?',(after['generation'],revision)).fetchone()
            if not marker or marker[0] != 'complete' or type(marker[1]) is not int or not 0 <= marker[1] <= MAX_DETAILS:
                return None
            details = db.execute('SELECT entity_type,entity_id,category FROM catalog_change_detail WHERE generation=? AND revision=? ORDER BY entity_type,entity_id,category',(after['generation'],revision)).fetchall()
            if len(details) != marker[1] or _digest(details) != marker[2]:
                return None
            result.append({'revision':revision,'details':details})
        return result
    except (sqlite3.DatabaseError, TypeError, ValueError, OverflowError):
        return None


def compact_change_details(db, keep_from):
    """Prune entity details before a monotonic floor inside a write transaction.

    Catalog-wide revision history remains intact. Consequently this bounds the
    retained detail interval only, not the total historical ledger size.
    """
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    if not db.in_transaction or type(keep_from) is not int:
        raise ValueError('An explicit transaction and integer floor are required')
    db.execute('SAVEPOINT catalog_evidence_compact')
    try:
        # Acquire the SQLite write lock before observing the current floor.
        db.execute('UPDATE catalog_revision_state SET revision=revision WHERE id=1')
        binding=current(db)
        if binding is None: raise ValueError('Catalog revision evidence unavailable')
        row=db.execute('SELECT earliest_revision FROM catalog_evidence_retention WHERE generation=?',(binding['generation'],)).fetchone()
        if not row or type(row[0]) is not int or not 1<=row[0]<=keep_from<=binding['revision']+1:
            raise ValueError('Invalid or decreasing retention floor')
        db.execute('UPDATE catalog_evidence_retention SET earliest_revision=? WHERE generation=?',(keep_from,binding['generation']))
        db.execute('DELETE FROM catalog_change_detail WHERE generation=? AND revision<?',(binding['generation'],keep_from))
        db.execute('DELETE FROM catalog_change_evidence WHERE generation=? AND revision<?',(binding['generation'],keep_from))
    except BaseException:
        db.execute('ROLLBACK TO catalog_evidence_compact');db.execute('RELEASE catalog_evidence_compact');raise
    db.execute('RELEASE catalog_evidence_compact')
    return {'generation':binding['generation'],'earliest_revision':keep_from,'latest_revision':binding['revision']}


def compact_revision_history(db, keep_from, *, discard_previous_generations=False):
    """Explicitly prune old ledger and detail records, retaining the current row.

    This is manual compaction, not an automatic total storage limit or archive.
    Historical receipts are independent captured evidence, not ledger entries.
    """
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    if not db.in_transaction or type(keep_from) is not int or type(discard_previous_generations) is not bool:
        raise ValueError('Invalid compaction request')
    db.execute('SAVEPOINT catalog_history_compact')
    try:
        db.execute('UPDATE catalog_revision_state SET revision=revision WHERE id=1')
        binding=current(db)
        if binding is None:raise ValueError('Catalog revision unavailable')
        generation=binding['generation']
        floor=db.execute('SELECT earliest_revision FROM catalog_history_retention WHERE generation=?',(generation,)).fetchone()
        if not floor or not floor[0]<=keep_from<=binding['revision']:
            raise ValueError('Invalid or decreasing history floor')
        db.execute('UPDATE catalog_history_retention SET earliest_revision=? WHERE generation=?',(keep_from,generation))
        db.execute('UPDATE catalog_evidence_retention SET earliest_revision=max(earliest_revision,?) WHERE generation=?',(max(1,keep_from),generation))
        for table in ('catalog_change_detail','catalog_change_evidence','catalog_revision_history'):
            db.execute(f'DELETE FROM {table} WHERE generation=? AND revision<?',(generation,keep_from))
        if discard_previous_generations:
            for table in ('catalog_change_detail','catalog_change_evidence','catalog_revision_history','catalog_evidence_retention','catalog_history_retention'):
                db.execute(f'DELETE FROM {table} WHERE generation<>?',(generation,))
        if current(db)!=binding:raise ValueError('Compaction invalidated current revision')
    except BaseException:
        db.execute('ROLLBACK TO catalog_history_compact');db.execute('RELEASE catalog_history_compact');raise
    db.execute('RELEASE catalog_history_compact')
    return {'generation':generation,'earliest_revision':keep_from,'latest_revision':binding['revision'],
            'previous_generations_discarded':discard_previous_generations}


def configure_history_retention(db, max_revisions):
    """Set an optional bound; enabling it prunes old generations immediately.

    With a positive configured limit, later writes retain at most that many
    catalog-wide revisions of the current generation. Entity details are
    independently bounded per revision. No archive is created.
    """
    from backend.recovery_admission import require_admitted
    require_admitted(db)
    if not db.in_transaction or (max_revisions is not None and (type(max_revisions) is not int or not 1<=max_revisions<=1000000)):
        raise ValueError('Invalid history retention policy')
    db.execute('SAVEPOINT configure_history_retention')
    try:
        db.execute('UPDATE catalog_revision_state SET revision=revision WHERE id=1')
        binding=current(db)
        if binding is None:raise ValueError('Catalog revision unavailable')
        if max_revisions is not None:
            floor=max(0,binding['revision']+1-max_revisions)
            compact_revision_history(db,floor,discard_previous_generations=True)
        db.execute('UPDATE catalog_history_policy SET max_revisions=? WHERE id=1',(max_revisions,))
    except BaseException:
        db.execute('ROLLBACK TO configure_history_retention');db.execute('RELEASE configure_history_retention');raise
    db.execute('RELEASE configure_history_retention')
    return {'max_revisions':max_revisions,'generation':binding['generation'],'revision':binding['revision']}
