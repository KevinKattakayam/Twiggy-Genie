# Allocation evidence: bounded operation and trust boundary

Allocation receipts are unsigned, owner-scoped captured evidence, not checkout or
requirement authorization. Captured-evidence verification uses the application
allocation verifier; the separate `evals.receipt_reference_26` implements only a
small synthetic one-slot reference. A matching digest or receipt identity is not
issuer authentication, and an administrator able to alter the database can
alter evidence. A trusted signing service and its key lifecycle are not deployed.

The existing lazy `CREATE TABLE/INDEX IF NOT EXISTS` initialization adds the v1
receipt table and owner index; it does not implement a general migration framework.
Before upgrading a persistent deployment, stop writers and create and verify an
owner-only SQLite backup using SQLite's online backup API or a consistent offline
copy. Retain the original database and old application release. Test the upgrade on
an isolated copy. If interrupted, restore the verified backup or forward-recover
on a copy after examining integrity; no automatic rollback is claimed. Existing
unknown schema versions and mixed-version upgrade compatibility are not verified.

Creation occurs inside the meal-intent `BEGIN IMMEDIATE` transaction. Duplicate
identities return the original record before capacity checks. At 100 receipts per
owner, new distinct receipts fail without deleting old evidence; individual records
are capped at 100000 UTF-8 bytes. Owner deletion is not implemented; foreign keys
prevent deletion of referenced owners when enabled. Retention is indefinite until
an explicit supported administrative retention policy is implemented, so total
storage grows with the number of owners. No automatic deletion is performed.
Application-level storage is not protection against a privileged database operator.

The isolated connected runner includes a prepared actual application process restart
and reauthentication; only an executed scenario artifact establishes acceptance.
