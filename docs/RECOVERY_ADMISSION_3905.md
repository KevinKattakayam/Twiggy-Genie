# Revision .39.05 recovery admission — partial, opt-in

The `TWIGGY_RECOVERY_REFERENCE` environment variable enables the shared
single-host admission path for an explicitly enrolled SQLite database.
`backend.recovery_admission.connect` takes the `.lock` shared flock, validates
the owner-only external reference and `restore_lab_identity`, and holds the
lock until the returned SQLite connection is closed. The restoration laboratory
uses the same lock exclusively. Supported code must acquire that lock before
SQLite transaction locks; restoration takes the exclusive lock before opening
SQLite. Guarded connections must be closed promptly. No database connection
should be held across external provider calls. Advisory locks protect only
participating processes and do not protect against privileged SQL/file writers.

Explicit laboratory enrollment can be exercised only on disposable databases;
there is not yet an approved production bootstrap or migration procedure. A
configured missing or malformed reference, non-ready reference, or mismatch
fails closed. An enrolled database also fails closed when the environment
reference is absent. Non-enrolled legacy databases remain operational without
the environment variable and do not receive recovery protection. The reference
is outside the SQLite backup; rolling back both is out of scope. `/ready`
returns unavailable when admission fails.

`proposals.state_fingerprint` includes the enrolled deployment, database and
epoch; recommendation contexts, proposals and accepted meal fingerprints use
this value. Checkout previews store an additional binding, checked before a new
placement; already committed checkout retry follows the existing idempotent
branch. Other prepared operations and provider continuation are NOT epoch-bound.
After a restore, the laboratory continues to block all admissions in
`RECONCILIATION_REQUIRED`. There is no reviewed reconciliation model, safe
return-to-ready, scoped resumption, or supported operator restoration workflow.
Do not use `restore_lab` to restore the actual application database.

## Entrypoint coverage audit

| Entrypoint and transaction | Existing scope | .39.05 participation and verification |
| --- | --- | --- |
| `backend.dev_api.connect/initialize`, `backend.app.setup/ready` | database setup and readiness | Shared lock covers connection lifetime when enrolled; readiness reports unavailable. Local and connected synthetic tests. |
| `backend.app` HTTP profile, account, catalog and official MCP authentication/tools | owner-bound reads and commerce calls; each service owns its transaction | Uses shared factory, including readiness formerly using raw SQLite. Synthetic two-process HTTP/MCP fence tested; exhaustive routes not independently verified. |
| `backend.genie`, `recommendation_assurance`, `recommendation_recomputation`, `request_store` | session-owned conversation and read-only evidence; proposal execution delegates | Factory lock on each connection; fingerprint carries epoch. No connected post-restore context acceptance. |
| `backend.proposals.create/apply`, `meal_intent`, `commerce.update_cart/preview/place/track` | owner-bound reviewed and commerce transactions | Factory lock held through close; proposal/allocation fingerprints and confirmation binding include epoch. Local synthetic rotation and retry tested; checkout/cancel matrix incomplete. |
| `backend.cart_lifecycle`, `cart_outbox`, `contract_recovery` | operation preparation, dispatch, reconciliation and internal outbox claims | Factory lock per connection; worker claim tested against prepared-state fence. Prepared operation identities themselves are not epoch-bound. |
| `backend.recovery.save/lookup/forget` | owner recovery journal and historical lookup | Raw read/write connections replaced by factory. Fails closed during recovery; read-only recovery inspection is not yet available. |
| `tools.sqlite_backup.backup` | owner-controlled backup read | Source now uses factory; destination is a new separate SQLite file. Its backup does not implement restore reconciliation. |
| `catalog_revision.replace_catalog/compact_change_details`, receipt operations | caller-owned database transaction | Inherit admission only when passed an admitted connection; no independently exposed general catalog mutation endpoint. Caller responsibility remains a coverage gap. |
| `backend.restore_lab` and fixture/import/acceptance tooling | laboratory restore and new synthetic database initialization | Laboratory uses direct SQLite under its own lock and is not a production recovery procedure. Import/admin/maintenance paths are not comprehensively admitted; do not claim full coverage. |

The local connected test exercises synthetic HTTP token issuance, official MCP
cart mutation, two application processes, `/ready`, and an outbox claim during a
prepared transition. It does not restore a running application or establish
post-restore reconciliation. Record-level recovery and unknown post-backup
operations remain unresolved; absence is never proof of noncommit.

## Revision .39.06 continuation

`recovery_admission.require_admitted` rejects caller-owned unguarded connections
for enrolled/configured databases at catalog mutation/compaction, receipt
storage/loading, and catalog/receipt/cart lifecycle/outbox setup boundaries.
It does not establish complete caller-owned, import, maintenance, recovery or
worker coverage. Direct privileged SQLite/file access remains outside the
cooperative trust boundary. Existing unenrolled legacy behavior is preserved.

`cart_lifecycle.prepare` stores the current enrolled recovery binding for newly
prepared operations. `dispatch` and `commerce.update_cart` reject a stale
pending binding under their SQLite write transactions. `reconcile` reports
`UNKNOWN` rather than `NOT_COMMITTED` when a pending binding is stale and no
commit record exists. An independently recorded committed operation is still
recoverable as an idempotent retry. Legacy unenrolled operation behavior remains.

A `workflow_context.Workflow` created by Genie in enrolled mode captures the
recovery binding. `genie.call` checks it immediately before a model-originated
mutation and plain version-bound cart preparation checks it again inside the
transaction. This does not establish end-to-end transaction-bound epoch coverage
for every MCP tool or durable provider continuation; no database lock is held
across provider calls. Unknown mutation outcomes retain their existing fence.

The connected synthetic HTTP/MCP test installs an older snapshot with the
existing `restore_lab` while two app processes participate in the fence. A
post-backup cart mutation disappears from that snapshot, and both processes
remain unavailable in `RECONCILIATION_REQUIRED`. This is a bounded laboratory
integration test, not a supported production restoration procedure: no complete
external operation evidence, durable reviewed reconciliation, safe return to
readiness or full mutation-entrypoint coverage has been established.

### Owner-scoped pending cart discovery

`genie.pending_cart_operations` calls `cart_lifecycle.list_pending` through the
normal admitted read connection and returns only unresolved operation IDs and
states for the authenticated owner. It does not reconcile or dispatch them.
The customer may explicitly request the existing owner-scoped transactional
reconciliation endpoint; this can fence a noncommitted version-bound cart
addition or recognize an authoritative committed record. Missing or mismatched
recovery evidence remains unknown. The journal is stored in the primary
SQLite database, so these semantics do not establish operation identity or
outcome after loss or rollback of that database. Synthetic HTTP/MCP tests use
fault injection and process restart; production restoration remains open.
