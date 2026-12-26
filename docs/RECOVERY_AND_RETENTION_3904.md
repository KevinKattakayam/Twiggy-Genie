# Revision .39.04 intermediate research work

> Historical revision .39.04 snapshot: later cooperative application admission and synthetic recovery pilots are documented separately. This document does not establish current coverage or production restoration safety.

## Restoration laboratory — not a supported restore procedure

`backend.restore_lab` contains an experimental cooperative single-host protocol
for disposable synthetic databases. It has explicit enrollment, a private
external JSON reference, stable random deployment/database identities, epochs,
`READY`, `RESTORE_PREPARED`, `RESTORE_IN_PROGRESS` and
`RECONCILIATION_REQUIRED` states, fsynced atomic reference replacement and a
shared/exclusive advisory lock. An interrupted install can be replayed from the
same fingerprinted backup, and a completed restore stays blocked. Pending
proposal and confirmation rows in that synthetic copy are invalidated.

The production FastAPI, MCP, recovery, cart lifecycle and worker entrypoints do
NOT use this lock or reference. In particular `backend.recovery.save` and
`lookup` open SQLite directly. Process-local recommendation references and
other consequential paths are not bound to the external epoch. Thus the lab
cannot safely fence a running application or guarantee authorization freshness;
it must not be used against a real database. There is no supported reconciliation
or return-to-ready workflow, backup provenance trust service, or handling of
all interruption and SQLite sidecar cases. A missing post-backup operation is
unknown, never proof of noncommit. The lab's tests deliberately keep all
admission blocked after restoring a snapshot with a potentially lost operation.
An operator must not use this prototype to restore the application.

The reference is outside the SQLite backup, but an attacker able to roll back
both reference and database remains outside the trust boundary. This is not
distributed consensus. Complete implementation requires a reviewed application-
wide admission contract, all direct SQLite boundaries, durable operation and
external service reconciliation, epoch binding and actual connected acceptance.

## Entity-detail retention

`catalog_revision.compact_change_details` removes entity evidence before a
monotonic per-generation `earliest_revision` in a caller-owned SQLite write
transaction. Readers whose requested interval predates that floor receive
`None` from `changes_between`, forcing the existing conservative recomputation
path. The catalog-wide revision history and authorization bindings are not
reset. Tests cover retention boundaries, change and reversal, reopen, generation
replacement, and concurrent SQLite processes.

Only entity-detail storage can be compacted; catalog-wide revision history and
old generation data are still unbounded. No scheduling, archive, automatic
retention configuration or production-wide lifecycle has been implemented.

## Ranking evidence

The independent fixture oracle now compares three known three-candidate
lowest-subtotal rankings, including ties, against the existing production
recommendation verifier. It does not prove discovery, newly eligible candidates,
other ranking rules or ranking-aware selective execution. This remains local,
fixture-based evidence, not externally independent evaluation.
