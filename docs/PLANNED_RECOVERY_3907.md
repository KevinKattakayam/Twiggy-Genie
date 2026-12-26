# Revision .39.07 planned-recovery pilot

This is a **synthetic-only pilot**, not a supported production restore procedure.
`planned_recovery` rejects use unless explicitly enabled and both database and
reference resolve beneath `/tmp`. Its operator CLI is
`python -m tools.planned_recovery_pilot --help`. No real database should be
restored with it.

The pilot selects planned restoration with an intact primary database. Under the
existing exclusive cooperative recovery lock, `create_backup` uses SQLite's
backup API and stores an identity-bound, SHA-256 checked SQLite snapshot outside
the database in an owner-only reference directory. The boundary is the snapshot
itself, including its deployment/database identity, epoch, catalog generation
and revision; it is not a cross-file atomic operation sequence number. Later,
`prepare` fences admitted application processes, takes a second consistent
pre-restore snapshot, validates it and durably advances the reference epoch.
Only SQLite rollback-journal (`DELETE`) mode is admitted. The existing laboratory
installer places the older backup and keeps the application fenced.

The review compares bounded identified committed cart operations and orders in
the two snapshots, and checks for unresolved cart dispatch, contract, placement
and processing-outbox states. Counts are not a complete account of all changes
or external effects. A missing record is not evidence of noncommit. When no
known uncertainty exists, an operator may review the explicit action
`CANCEL_ROLLBACK_ADOPT_PRE_RESTORE`: this **cancels the requested historical
rollback**, replaces the older snapshot with the exact preserved pre-restore
snapshot, advances its epoch, invalidates pending proposals and confirmations,
and returns the enrolled application to readiness. It does not replay a cart
operation or reconstruct data into the older backup. A digest binds the review
to both snapshots, restored image and epoch. A durable `RECONCILING` reference
fences interrupted adoption and allows the same snapshot adoption to be retried.

The snapshot is authoritative only for the participating single-host SQLite
simulator and only while the current database exists and all supported writers
honour the cooperative fence. Existing import/maintenance/caller-owned coverage
is incomplete. The pilot does not prove that every external operation is known,
does not reconcile external payment or delivery, and does not support disaster
recovery when the current database or trusted reference is lost. A privileged
actor able to roll back both database and reference is outside the trust model.
Snapshot artifacts are retained without automated archival or total storage
bounds; this is a remaining requirement, not a production retention policy.

Crash semantics: before the reference is updated, an orphaned snapshot is not
admitted as evidence; after preparation, admissions remain fenced. A missing or
changed snapshot, mismatched review, unknown dispatch or interrupted adoption
remains blocked. There is no arbitrary operator acknowledgement or force-ready
path. A crash after installing the pre-restore snapshot but before `READY` leaves
`RECONCILING`; reapplying the same reviewed snapshot is permitted. This is not
atomicity across SQLite and the external reference.
