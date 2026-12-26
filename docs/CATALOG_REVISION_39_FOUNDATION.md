> **Historical snapshot:** This is the revision .39 foundation record, not the current implementation contract. Later revisions added entity-level evidence, retention and recovery-related work; consult the current source and feature register for present scope and limitations.

# Revision .39: SQLite ledger foundation (incomplete)

The authoritative development catalog is the single `development_catalog` JSON row. `commerce.setup` initializes an absent row, migrates legacy source metadata, and preserves existing contents. `tools/import_catalog.py` and `tools/import_organizer.py` initialize separate databases through setup; direct SQL updates of this row appear in tests. No production administrative fact mutation API was identified in this audit. Changes to the JSON cover restaurant and dish facts, prices, status, dietary, allergens, spice and other facts together. The `source` column and `catalog_provenance` are source labels/evidence, not historical authoritative state. A copy or replacement of a database outside these SQLite operations cannot be detected by this ledger.

`backend.catalog_revision.setup` installs a generation, revision, history and SQLite triggers after existing catalog initialization. Mutations of the row and ledger are atomic in the same SQLite transaction. Generation is a random 128-bit identity, revision starts at zero and advances for text changes, including reversal. Identical text writes do not advance; semantically equivalent differently serialized JSON conservatively advances. Delete/reinsert gets a new generation. History retains catalog-level categories, source, timestamp and revision links, without full catalog copies. History is unbounded pending an explicit safe retention design. It begins at installation, not before; no reconstruction of past changes is claimed. `current` returns no binding when the current generation has missing revision numbers. The ledger assumes authorized processes do not tamper with its schema or history and does not prove authenticity against a privileged database writer.

This is a foundation, not a completed authoritative change contract. It does not identify changed entity/fact, validate complete historical links, detect database replacement or schema tampering, enforce history retention, or integrate history into recomputation, proposals, receipts, allocations, checkout or authorization. Snapshot fingerprints still permit change-and-revert authorization gaps. Do not activate selective execution based on this ledger. Existing single-candidate recomputation remains non-authorizing. Revision granularity needs a reviewed mutation and dependency contract before authorization integration; indiscriminate catalog-wide invalidation has not been adopted as a substitute for the requested dependency semantics.

Focused standard-library tests exercise row update, rollback when history recording fails, no-op, change and reversal, reopen, delete/reinsert, missing history and concurrent processes. Application setup integration, authenticated acceptance and full regression require the project runtime. The previous container image cannot be inspected here because Docker socket access is denied; `/opt/twiggy-env/bin/python` and system FastAPI are absent.

## Revision .39.02 continuation

`proposals.state_fingerprint` now includes the complete catalog generation and
revision in addition to user, cart and catalog state. Recommendation contexts,
review proposals and accepted meal allocation fingerprints use this conservative
binding. `commerce.preview` persists a separate revision binding and `place`
compares it in the same immediate transaction before a new order is placed.
The already-consumed confirmation branch still returns the existing order before
checking the current revision. Unbound old previews and missing or malformed
history fail closed. Unrelated catalog updates also require new review. Stored
receipts are historical evidence and must not be treated as current authority.

These bindings do not solve rollback of an entire database including its
confirmations, ledger and history: no independent trusted reference exists. A
backup restoration must be treated as an authorization-recovery event and
pending approvals invalidated using an independently controlled recovery epoch
before service resumes; that procedure and a trusted external epoch are not yet
implemented. This change does not provide selective fact evidence, semantic JSON
normalization, entity-level tracking or a multi-candidate graph. Existing
conversational repair after a catalog reversal did not offer a renewed review in
one fixture; explicit allocation review through the proposal service was used in
the test and the product workflow remains unfinished.
