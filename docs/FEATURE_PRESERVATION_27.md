# Feature preservation and activation register — revision .27

No roadmap mechanism is removed. The completion gates below are outstanding,
not claims of acceptance. The final red-team research source remains unavailable;
the nine-source requirement reconciliation is incomplete.

| Mechanism | Present boundary / blocker | Next substantive action and activation gate |
| --- | --- | --- |
| Provider-independent runtime and fallback | Groq has a process-local health circuit; OpenAI and demo do not use it; no cross-provider fallback or durable coordination. | Add typed adapter capabilities and budgets, mutation-outcome reconciliation and deterministic integrated fault tests before enabling fallback. |
| Concurrent commerce | Synchronized in-process ASGI review and duplicate-checkout races with seeded sessions; MCP is locally substituted in the checkout fixture; process/network overlap is unverified. | Isolated authenticated TCP/multi-process tests and post-commit response-loss recovery; one persisted order and no partial state. |
| Accuracy laboratory | Versioned synthetic development registry; not held out or end-to-end. | Independent held-out application and multi-turn cases with case provenance, failure adjudication and separate metrics. |
| Selective graph invalidation | Conservative invalidation remains; dependency completeness not established. | Establish one complete dependency slice, compare with full recomputation, enable only after zero missed invalidations. |
| Conversation and clarification | Narrow typed spice and meal workflows; no general language assurance. | Expand supported language with independent negation, scope and multi-turn reference cases. |
| Exact diagnosis and counterfactuals | Bounded candidate spaces; independently reviewed budget changes; no general minimum cardinality claim. | Expand authoritative constraints, independent references and connected stale-state cases. |
| Optimization and proactive repair | Fixed supplied pools and bounded scenario comparisons; no complete catalog or robustness claim. | Validated configurable resource admission, pagination/background execution, independent scenario comparisons. |
| Decision receipts | Owner-scoped durable unsigned allocation evidence; no issuer authenticity or privileged-DB integrity. | Trust model, managed signing keys/rotation when available, independent verifiers, migration and retention tests. |
| Persistence and events | SQLite-centric transactions; no accepted multi-worker PostgreSQL, outbox or recovery workers. | Repository/transaction boundaries, migrations and actual PostgreSQL, outbox and crash-recovery acceptance. |
| Policy and security | Existing owner isolation, authorization and approval boundaries; comprehensive security acceptance unfinished. | Complete scoped policy, injection and dependency tests, secrets handling and independent security review. |
| Observability and reliability | Existing diagnostics and bounded deterministic fixtures; no measured production SLO. | Privacy-conscious tracing, metrics, repeated multi-turn and fault-injection laboratory with measured SLIs. |
| Browser and product integration | Chromium namespace/sandbox incompatibility in current environment; no browser acceptance. | Use an authorized disposable VM or CI with sandbox support and run desktop/mobile approval and recovery flows. |
| HTTPS deployment, MCP and recovery | MCP bounded connected coverage exists; secure persistent deployment, external interoperability and recovery remain unfinished. | Secure deployment, external MCP tests, backup/restore exercises and operational acceptance. |
| Private publication | Independent publication lane; last recorded 35 paths and organizer-fixture provenance hold. | Complete manual review, portable tests, history review and guarded private push in that lane. |

Existing limits on slots, candidates, assignments, scenarios, receipts, tool calls
and durations are current resource/security controls, not proofs of fundamental
domain limits. Expansion requires validated configurable budgets, admission,
cancellation and honest incomplete-result semantics; unbounded search is not an
acceptable substitute. Protected diets, allergens, locks and authorization are not
relaxable to improve benchmark results.

## Revision .28 continuity

The Groq circuit registry now distinguishes configured model identities inside a
single process and has a bounded capacity. This is not a unified provider adapter,
workflow budget, safe cross-provider fallback, or distributed health service.
The acceptance-only two-process TCP transaction gate is outside the production
entrypoint. Duplicate checkout, uncertain-response recovery and provider fallback
still require actual connected acceptance. Independent held-out application cases,
selective-invalidation activation, and transactional outbox remain future work.

## Revision .29 continuity

The Groq provider-call path now uses a typed adapter and bounded provider-attempt
budget. Test-only adapters exercise selection before any tool dispatch; actual
Genie configuration still exposes only the Groq adapter through this boundary.
OpenAI migration, configured safe cross-provider fallback, whole-workflow/tool
budgets, token and cost accounting, and authoritative mutation reconciliation
remain required. A test-only isolated MCP response-loss recovery scenario has
been prepared; do not infer execution from the fixture. The two-process checkout
race, new frozen held-out application corpus, graph activation and transactional
outbox remain outstanding.

## Revision .30 continuity

An explicitly configured `TWIGGY_GROQ_FALLBACK_PROVIDER=openai` permits a
Groq-to-OpenAI fallback before a model tool has been dispatched, provided the
OpenAI key and model are configured. It is disabled by default and must not be
used without authorization to transmit the conversation to that provider.
The standalone OpenAI and deterministic execution paths are not yet unified.
The budget applies to provider attempts, not the entire workflow, tools, token
or cost usage. Committed/unknown-operation reconciliation and continuation,
shared multi-worker health, configured deterministic adapters, and authenticated
connected fallback acceptance remain outstanding. No live provider reliability
has been established.

## Revision .31 continuity

Groq's opt-in OpenAI fallback may continue after completed `view_cart`,
`get_menu` or `search_restaurants` calls, carrying the actual tool result. Any
other model tool blocks automatic switching. Standalone OpenAI provider requests
now use the common attempt boundary but retain their own protocol and tool loop;
the deterministic domain script remains separate. Tool admission uses the
provider-call deadline and existing tool count, but pre-provider operations,
in-flight tools, tokens and reconciliation are not end-to-end budgeted. A
completed mutation is not automatically replayed or reconciled for fallback.
Actual mutation-aware reconciliation, generalized configuration, compatible
provider routing and shared provider health remain planned.

## Revision .32 continuity

The streamed chat initializes a process-local owner-bound workflow context before
its existing route. The context supplies the provider-attempt deadline and MCP
admission limit, records reported usage without inventing missing values, and
conservatively fences further consequential MCP dispatch after an uncertain call.
Validated integer server settings are `TWIGGY_WORKFLOW_SECONDS` (1–300),
`TWIGGY_WORKFLOW_PROVIDER_ATTEMPTS` (1–10),
`TWIGGY_WORKFLOW_PROVIDER_SECONDS` (1–120), and `TWIGGY_WORKFLOW_MCP_CALLS`
(1–100). Defaults are 120, 5, 20 and 32. A dispatched write is not cancelled
at the interactive deadline; existing uncertainty handling remains authoritative.
These settings do not cover all synchronous application/database operations or
checkout/recovery, do not impose token or cost limits, and are not a durable
operation ledger. Generalized provider configuration, unified tool policy,
consequential-operation reconciliation and safe provider continuation remain
required. The isolated test-only provider fixture is not an external provider.

## Revision .33 continuity

A new SQLite `cart_operations_v1` row is written atomically with a supported
version-bound plain cart addition when an operation and workflow identity are
supplied. Same-owner, same-request retries return current cart state with the
original commit version; identity conflicts are rejected. A missing record is
UNKNOWN, never proof of noncommitment. Owner-scoped records are bounded to 1000
per owner and are not silently deleted. This slice contains committed evidence
only: no durable prepared/dispatch-pending journal, restart-surviving unknown
fence, noncommit proof, generalized cart-operation support, or outbox exists.
Provider switching after a confirmed cart addition is allowed only after the
owner-bound commit record and current cart version match; the switched provider
cannot perform another cart write in the same turn. A fresh explicit request may
start another operation. Broader reconciliation and token budgets remain open.

## Revision .34 continuity

For explicitly identified version-bound plain cart additions, an owner-scoped
SQLite dispatch extension persists PREPARED, DISPATCH_PENDING and
COMMITTED_PENDING_ACK until reconciliation closes the identity as COMMITTED or
NOT_COMMITTED. The common SQLite writer lock prevents a late dispatch after a
noncommit resolution. Other cart operations, reviewed changes, checkout and
external merchant mutations retain their existing recovery mechanisms and are
not covered by this lifecycle. The owner may read cart state and invoke the
specific reconciliation endpoint while a cart-operation fence is active.

The cart-add outbox stores minimal events atomically with journalled additions.
`python -m tools.run_cart_outbox --database PATH` runs a bounded internal audit
projection. Claims use expiring leases and bounded attempts; terminal events
remain DEAD for inspection. This is not external delivery or a complete recovery
worker platform. Existing .33 events are not retroactively backfilled. The 1000
operations-per-owner admission limit remains; no archival or deletion is
implemented, and unresolved identities must never be silently removed. Provider
continuation after a process restart, general token budgets and broad multi-worker
acceptance remain unfinished. A verified backup and migration procedure remains
required for real deployments; no safe production rollback is claimed.

## Revision .35 continuity

Explicitly identified, version-bound plain additions are prepared at the MCP
handler even when invoked directly. `view_cart` accepts an explicit operation
identity and `reconcile=true` for owner-authorized recovery without adding a
ninth tool; model-dispatched recovery arguments are rejected. Unidentified
legacy MCP edits remain available but cannot provide pre-receipt identity
assurance. SQLite lifecycle states and the existing 1000-record admission
boundary remain; safe archival, two-process duplicate checkout, post-restart
provider continuation and externally durable event delivery remain required.

The .35 source includes acceptance fixtures for two independently authenticated
MCP checkout attempts on separate processes and for a lost MCP placement response
followed by restart and confirmation-based retry. These tests are synthetic and
must not be described as passed until their scenario artifact is inspected. The
combined Genie unknown/fence/retry lifecycle, safe long-term identity archival,
post-restart provider continuation and external outbox effects remain open. A
separate acceptance-only worker deliberately stalls after claiming an internal
outbox event, allowing a test to kill it and verify lease recovery by another
process; this does not establish an external exactly-once delivery guarantee.

## Revision .39 reconciliation — provisional foundation

The canonical register retains all earlier outstanding gates. Original nine-source
section mappings and the final red-team source remain unavailable: these are
reconciliation gaps, not inferred requirements. The following stable identities
cover affected slices; status applies only to the described scope.

| ID and source | Status and implementation | Evidence and limits | Completion gate |
| --- | --- | --- | --- |
| R39-CATALOG, revision .39 §§3–6 | FOUNDATION_ONLY: `backend/catalog_revision.py` (`setup`, `current`), `backend/commerce.py` (`setup`) | Standard-library SQLite tests cover catalog-wide changes and rollback; no connected verification or fact-level evidence. | Complete mutation-boundary audit, entity/category evidence, history completeness, migrations and replacement semantics; test integrated and authenticated paths. |
| R39-AUTH, §§7–9 | PARTIALLY_IMPLEMENTED: existing `backend/proposals.py`, `backend/commerce.py`, `backend/meal_intent.py` | Snapshot-based bindings remain vulnerable to change-and-revert; ledger is not an authorization binding. | Dependency-aware revision binding and connected stale proposal, allocation, repair and checkout rejection. |
| R39-GRAPH, §§10–13 | PARTIALLY_IMPLEMENTED: `backend/intent_graph.py`, `backend/recommendation_recomputation.py` | Existing narrow one-candidate read-only reuse; no multi-candidate operational propagation or ranking proof. | Complete dependency contract, selective propagation, pool discovery, final verification and conservative fallbacks. |
| R39-CORRECTNESS, §§14–16 | FOUNDATION_ONLY: `backend/decision_recomputation.py`, `evals/selective_recomputation_38.py` | Historical .38 differential comparison; no .39 domain oracle or independent acceptance. | Bounded independently coded oracle and difficult differential cases with zero missed consequences. |
| R39-EFFICIENCY, §§17–18 | NOT_STARTED for .39 | Prior .38 timings show no supported advantage. | Repeated whole-path benchmark with workload sizes, tails, memory and agreement. |
| R39-APPLICATION, §§19–22 | PARTIALLY_IMPLEMENTED: existing catalog adapters and .38 application evaluations | Prior 20 discovery and 11 conversation cases; no new .39 catalog or live-model evaluation. | New frozen unfamiliar cases, authenticated acceptance and authorized live-provider harness. |
| R39-REGRESSION, §§23–25 | BLOCKED: local runtime dependencies and Docker socket unavailable | .38 evidence preserved, not rerun; .39 final-source discovery not executed. | Restore isolated runtime, run full discovery and affected connected scenarios, then complete source-bound reconciliation. |

The .39 ledger is a recoverable intermediate, not a release or acceptance
checkpoint. Remaining enterprise workstreams and previous completion gates above
remain binding. No publication or external inference is authorized by this entry.

## Revision .39.02 continuation

| ID | Status and actual scope | Verification and remaining gate |
| --- | --- | --- |
| R39-CATALOG | PARTIALLY_IMPLEMENTED: `catalog_revision.setup/current`; catalog-wide generation and revision, complete-number history check, triggers and malformed/missing evidence fail-closed. | SQLite tests cover six concurrent processes, rollback, reopen, replacement and reversal. Entity/fact evidence, semantic no-op classification, backup rollback protection and connected mutation coverage remain. |
| R39-AUTH | PARTIALLY_IMPLEMENTED: `proposals.state_fingerprint/current`, `meal_intent.allocation_state`, `commerce.preview/place`, `decision_recomputation.recompute`. Catalog-wide revision invalidates pending review and confirmation; committed checkout retry remains recoverable. | Local recommendation and repair cases and one actual authenticated MCP checkout reversal case passed. Connected allocation, repair and recommendation reversal, restart, concurrency and whole-database restore are not accepted. Conversational re-review after reversal remains a product gap. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: .38 single-candidate read-only feasibility reuse remains; no .39 multi-candidate traversal, ranking or complete change evidence. | Implement dependency contract, authoritative change classification, candidate discovery, transitive propagation, final verification and independent comparisons. |
| R39-REGRESSION | PARTIALLY_IMPLEMENTED: existing verified runtime and isolated Docker image located; prior failed evidence retained. | Final-source discovery, application case regressions and affected connected scenarios must pass against an immutable source fingerprint. |

A database restored together with its own history cannot detect its rollback.
External trusted recovery-generation control and an operator restoration process
remain mandatory. Original Phase A–M requirements and earlier outstanding gates,
including unfamiliar catalogs, live-model readiness and independent optimization,
remain binding. The missing research sources are not reconstructed here.

## Revision .39.03 intermediate reconciliation

| ID | Status and supported scope | Verification and completion gate |
| --- | --- | --- |
| R39-CATALOG | PARTIALLY_IMPLEMENTED: `catalog_revision.setup`, `replace_catalog`, `classify`, `changes_between`; controlled transactional JSON mutations record bounded entity/field evidence, raw SQL writes remain incomplete. | Focused SQLite evidence includes rollback, concurrent processes, reversal and missing detail. Complete mutation entrypoint integration, safe total retention and restoration epoch remain. |
| R39-AUTH | PARTIALLY_IMPLEMENTED: .39.02 catalog-wide proposal and checkout revision bindings retained; `genie.eligible_workflow` adds an explicit renewed-review route for verified unchanged assignments. | One local synthetic mocked-provider conversation and .39.02 connected checkout evidence; connected recommendation, allocation, repair and re-review reversal still required. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: `recommendation_recomputation._multi_evidence`, `_multi_reusable` and `recompute` use existing graph traversal and complete change evidence for fixed verified candidates, empty carts and read-only feasibility only. | Local differential and authenticated HTTP tests cover one relevant price change. Discovery, ranking, shared/scoped requirements, broader malformed-evidence cases and final verification remain. |
| R39-CORRECTNESS | PARTIALLY_IMPLEMENTED: independently coded `test_bounded_domain_oracle_3903` compares ten simple one-dish statuses/subtotals. | The oracle does not cover ranking, allocation or all domain cases and is not externally independent. Full production-domain and connected comparisons remain. |
| R39-RECOVERY | NOT_STARTED: independently trusted recovery epoch, restore procedure and rollback acceptance remain required. | Restoring the database and its own ledger together cannot detect rollback. |
| R39-EFFICIENCY | NOT_STARTED: no repeated whole-path .39.03 comparison or performance claim. | Measure full, conservative and selective paths including discovery, verification and memory across representative workloads. |

All earlier Phase A–M and publication gates remain binding. The final red-team
research source and full nine-source reconciliation remain unavailable. This
intermediate work is not a complete .39.03 release or production validation.

## Revision .39.04 intermediate reconciliation

| ID | Status and scope | Local evidence and remaining completion gate |
| --- | --- | --- |
| R39-RECOVERY | FOUNDATION_ONLY: `backend/restore_lab.py` implements an experimental external-reference state machine and cooperative admission for disposable databases only. | Local interruption, reference loss, epoch mismatch and separate-process lock tests. Production entrypoints are not fenced or recovery-generation bound; restoration and reconciliation are not accepted. |
| R39-CATALOG | PARTIALLY_IMPLEMENTED: `catalog_revision.compact_change_details` and `catalog_evidence_retention` track the retained entity-detail floor without resetting revision identity. | Local boundary, restart, reversal and concurrent-process tests. Global ledger retention, archival, configuration and connected acceptance remain. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: .39.03 fixed-pool read-only selective slice retained; contexts outside retained evidence fall back. | Additional local retention-boundary differential cases. Complete discovery, ranking-aware execution, scoped constraints and connected matrix remain. |
| R39-CORRECTNESS | PARTIALLY_IMPLEMENTED: bounded domain oracle adds three independent known-price ranking/tie scenarios. | Discovery, unknown cases across larger pools, independent allocation oracle and broad differential agreement remain. |
| R39-EFFICIENCY | NOT_STARTED: no repeated end-to-end benchmark or supported speedup claim. | Measure the full production discovery/verification/ranking pipeline after it exists. |

All prior requirements, including unfinished live-provider, optimization,
PostgreSQL, security, observability, browser and external interoperability gates,
remain binding. The unavailable final red-team report is not reconstructed.

## Revision .39.05 intermediate reconciliation

| ID | Status and actual scope | Evidence and completion gate |
| --- | --- | --- |
| R39-RECOVERY | PARTIALLY_IMPLEMENTED: `recovery_admission.connect`, `dev_api.connect`, `app.ready`, `recovery.save/lookup`, and backup reader participate when an external reference is explicitly configured and the DB is enrolled. | Local transaction and synthetic two-process HTTP/MCP/worker fencing tests; legacy unconfigured DBs are not protected. Audit remaining import, maintenance, direct caller-owned DB and worker boundaries. |
| R39-AUTH | PARTIALLY_IMPLEMENTED: `proposals.state_fingerprint` binds enrolled epoch; `commerce.preview/place` bind confirmation epochs while preserving committed retry. | Local synthetic epoch rotation only; prepared operations, provider continuation and connected post-restore matrix remain. |
| R39-RESTORE | FOUNDATION_ONLY: `.39.04 restore_lab` remains blocked after restoration; no supported live restore, durable per-operation reconciliation or reviewed return-to-ready exists. | Implement independently trusted evidence and all-path admission before any production restoration claim. Absence after restoring a backup is not noncommit evidence. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: prior fixed-pool read-only slice retained. | Complete candidate discovery/ranking, total history retention and full efficiency research remain. |

All earlier Phase A–M, security, live-provider, PostgreSQL, browser,
interoperability and research gates remain open. The unavailable final red-team
source is not reconstructed. This entry is not production validation.

## Revision .39.06 intermediate reconciliation

| ID | Status and actual scope | Verification and completion gate |
| --- | --- | --- |
| R39-RECOVERY | PARTIALLY_IMPLEMENTED: `recovery_admission.require_admitted` guards caller-owned catalog/receipt and selected setup/outbox functions for enrolled databases. | Local raw-connection rejection and admitted-connection tests. Import, maintenance, other caller-owned boundaries, explicit enrollment and connected coverage remain. |
| R39-OPERATIONS | PARTIALLY_IMPLEMENTED: `cart_lifecycle.prepare/dispatch/reconcile`, `commerce.update_cart`, `workflow_context.Workflow`, `genie.call` bind enrolled prepared additions and check provider workflow epochs. | Synthetic epoch rotation tests show stale pending dispatch blocked, unknown retained and known committed retry preserved. Other mutations and durable provider continuation remain unbound or incompletely verified. |
| R39-RESTORE | FOUNDATION_ONLY: connected synthetic test exercises the existing laboratory installation while two app processes remain fenced. | A post-backup mutation is absent after restore and readiness remains blocked. No supported production restore, authoritative complete external operation evidence, reviewed reconciliation or legitimate safe return-to-ready exists. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: prior fixed-pool informational reuse and detail-retention floor preserved. | Complete discovery/ranking, total-history retention, broader independent comparison and end-to-end efficiency remain required. |

All previous Phase A–M requirements and unresolved research-source gaps remain
binding. No external inference or production restoration acceptance is asserted.

## Revision .39.07 intermediate reconciliation

| ID | Status and actual scope | Verification and completion gate |
| --- | --- | --- |
| R39-EVIDENCE | PARTIALLY_IMPLEMENTED: `planned_recovery.create_backup/prepare` produce SHA-256-bound backup and pre-restore SQLite snapshots under the cooperative lock. | Synthetic-only planned restore with an intact primary database; no independent disaster-recovery journal, complete external-outcome evidence, operation sequence, retention or all-entrypoint acceptance. |
| R39-RECONCILIATION | PARTIALLY_IMPLEMENTED: `planned_recovery.review/cancel_rollback_and_adopt` bind a review to exact snapshots and return to readiness only by cancelling the rollback and adopting the preserved pre-restore state. | Synthetic local and connected cart/order pilots; unknown dispatch blocks. No reconstruction onto an older backup, general external operation reconciliation, operator identity or production recovery procedure. |
| R39-RESTORE | FOUNDATION_ONLY: existing `restore_lab` installer and guarded connections are exercised by the synthetic pilot. | Complete supported admission, journal-mode support, crash windows, genuine independent disaster evidence and production restoration remain required. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: earlier fixed-pool read-only graph slice preserved. | Discovery, ranking-aware execution, total-history retention and independent efficiency comparison remain open. |

All earlier Phase A–M, enterprise, research and publication gates remain
binding. The unavailable final red-team report is not reconstructed.

## Revision .39.08 intermediate reconciliation

| ID | Status and scope | Verification and completion gate |
| --- | --- | --- |
| R39-AUTH | PARTIALLY_IMPLEMENTED: existing recommendation, allocation, repair and checkout revision bindings remain; connected reversal and conversational fresh-review cases added to `test_genie.py` and `connected_flagship_acceptance.py`. | Synthetic HTTP/MCP scenarios cover stale rejection and fresh approval; broader cross-session, expiry and concurrent authorization matrix remains. |
| R39-GRAPH | PARTIALLY_IMPLEMENTED: `intent_graph.city_recommendation_graph/city_recommendation_affected`, `recommendation_recomputation.city_recommendations` and `genie.city_recommendation_recompute`. | Authenticated city-listing endpoint, empty cart, <=20 dishes, typed shared constraints and lowest-subtotal ranking; local differential and one connected pool-addition scenario. Named searches, larger pools, scoped meals, complete product UI and broader connected acceptance remain. |
| R39-CORRECTNESS | PARTIALLY_IMPLEMENTED: `test_city_domain_oracle_3908` uses two independently specified synthetic catalogs through the canonical adapter; `test_city_recomputation_3908` compares full/selective traversal. | Independent fixture expectations are bounded; full traversal shares production verifier. Broader cases, external evaluation and live-model accuracy remain. |
| R39-HISTORY | PARTIALLY_IMPLEMENTED: `catalog_revision.configure_history_retention/compact_revision_history` enable an explicit bounded current-generation ledger and conservative old-interval fallback. | Local compaction, restart, generation and concurrency tests; policy defaults to unbounded until configured, and operational deployment/retention acceptance remains. |
| R39-EFFICIENCY | PARTIALLY_IMPLEMENTED: `evals.city_graph_3908` compares full, conservative and selective service calls including final verification. | Limited to synthetic 5/10/20 candidate pools; HTTP, larger workloads and production effects are unmeasured. No superiority asserted. |

## Product integration continuation

| Requirement | Status and supported scope | Remaining completion gate |
|---|---|---|
| R39-PRODUCT-GRAPH | PARTIALLY_IMPLEMENTED: `frontend/index.html` and `frontend/app.js` expose `POST /api/genie/recommendations/city-recompute`; `recommendation_recomputation.city_recommendations` returns catalog-snapshot display labels. The check is informational and grants no selection or order authorization. | Browser acceptance; normal review and selection integration; city pools over 20 dishes, nonempty carts, scoped allocations and full product discovery remain unsupported by this path. |
| R39-ORGANIZER-APPLICATION | PARTIALLY_IMPLEMENTED: the local organizer adapter accepted 120 restaurants and 3,000 dishes. A scripted-provider diagnostic attempted all 40 supplied intents: 22 success, 18 indeterminate, zero recorded failures. The explicit `listed` simulator policy assumed availability for all 3,000 dishes because availability was absent. | Independent partitioned evaluation, verified live-model execution and browser acceptance; no claim that simulated availability represents live stock or that indeterminate outcomes succeeded. |
| R39-BROWSER | BLOCKED: the browser access host was unavailable during this continuation. Frontend syntax and authenticated HTTP/MCP checks are not browser acceptance. | Run desktop and mobile acceptance in an authorized sandboxed browser environment and capture private evidence. |

The existing incomplete restoration, independently durable recovery evidence,
complete authorization coverage, research reconciliation and enterprise gates
remain required. This continuation does not establish production readiness.
| R39-RECOVERY | PARTIALLY_IMPLEMENTED: earlier opt-in admission and synthetic rollback-cancellation pilot preserved. | Full operation evidence, disaster recovery, complete admission, reviewed reconciliation and supported real restoration remain required. |

All prior Phase A–M, provider, security, PostgreSQL, browser, interoperability,
publication and research-source gates remain binding. The unavailable final
red-team source is not reconstructed.

## Conversational city comparison continuation

| Requirement | Status and evidence | Remaining completion gate |
|---|---|---|
| R39-CITY-DISCOVERY | PARTIALLY_IMPLEMENTED: `recommendation_recomputation.city_recommendations` rediscovers the complete known city pool. Up to 20 entries use the existing selective graph; larger admitted pools use full recomputation and final verification. Default admission is 5000 listings, configurable via `TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES` (20–50000). An authenticated organizer-catalog HTTP chat check rediscovered and recomputed 500 Pune entries, with 290 verified and an unchanged cart; availability used the explicit listed-item simulator assumption. | Scalable admission and pagination; independent complete-catalog oracle; broader city and concurrent-workflow acceptance. This is informational and cannot authorize a cart or order. |
| R39-CITY-CONVERSATION | PARTIALLY_IMPLEMENTED: `genie.chat` routes an explicit unqualified request to compare dishes in the user's city to the city assurance path; `frontend/app.js` renders the resulting event. Existing recommendation contexts, active meal plans, pending proposals and scoped requirements remain on their normal paths. Connected tests verify reuse after repeat, one-candidate recomputation after a relevant change, cart preservation and retention of an existing meal plan. | Generalized typed conversational refinement, executable reviewed selection from these informational results, broader graph integration and actual browser acceptance remain. |
| R39-PRODUCT-BROWSER | BLOCKED: the computer-use browser access host was unavailable in the prior continuation. Syntax and HTTP tests are not browser verification. | Execute desktop/mobile workflows in an authorized sandboxed browser environment. |

The 40-intent organizer scripted diagnostic from the prior continuation remains
22 successful and 18 indeterminate, not a live-model score. Its evidence predates
this conversational city route. Recovery, transaction uncertainty fences,
provider continuation, PostgreSQL, security and all Phase A–M work remain
required; no production or disaster-recovery acceptance is implied.

## Reviewed city selection and operator acceptance preparation

| Requirement | Status and evidence | Remaining completion gate |
|---|---|---|
| R39-CITY-SELECTION | PARTIALLY_IMPLEMENTED: `recommendation_recomputation.city_recommendations`, `genie.city_selection_context`, `recommendation_assurance.issue` and the existing `recommendations/selection/review` proposal path support fresh owner-bound review of a verified city listing. The reference is not authorization; catalog/recovery fingerprint, cart version, intent revision and request revision are checked. Connected synthetic scenarios cover explicit approval, cross-account denial, change-and-revert rejection, fresh replacement review, and a pool above 20. | Browser and live-model acceptance; comparison-only extra budget and other unsaved restrictions remain read-only until separately reviewed; broader scoped allocation dependencies remain. |
| R39-LIVE-PILOT | BLOCKED: `tools/operator_groq_pilot.sh` prepares an intent-only synthetic Groq pilot using the explicitly selected model, source fingerprint, verified runtime and an operator-confirmed account quota/billing condition. It performs model discovery before inference. The key was unavailable here, so no live model or account-specific limit was verified. | Authorized operator execution and inspection, then independently paced ordinary, allocation, repair, checkout and organizer acceptance; actual usage and failures must be reported. |
| R39-BROWSER-OPERATOR | BLOCKED: `tools/operator_browser_acceptance.sh` and `operator_browser_inner.sh` prepare synthetic desktop/mobile checks under a Bubblewrap network namespace and local Chrome sandbox, with no unsafe fallback. The browser access host was unavailable here; the scripts have not yet established a browser pass. | Operator-run isolated browser preflight, actual screenshots and inspected results; repair demonstrated defects. |
| R39-PERSISTENT-DEPLOYMENT | BLOCKED: existing systemd/Caddy templates and `docs/DEPLOYMENT.md` provide a single-host staging runbook and external MCP smoke commands. No host, DNS, credential, HTTPS endpoint or paid service has been provisioned. | Authorized host and configuration, external official MCP and restart-persistence acceptance, edge limits, backup and recovery review. |

The complete Phase A–M enterprise work, including independently durable
recovery evidence, disaster recovery, PostgreSQL, provider continuation,
security and research reconciliation, remains binding. Synthetic local checks
are not production validation.

## Read-only post-loss approval retry

| Requirement | Status and scope | Remaining completion gate |
|---|---|---|
| R39-GENIE-POSTLOSS-RETRY | PARTIALLY_IMPLEMENTED: locally verified on disposable SQLite state; `recovery.save`, `recovery.lookup_approval`, migration `014_genie_approval_retries.sql`, and `genie.retry_approved_order` bind a hashed approval-review identity and stage to the existing owner/session-scoped recovery record. The retry reads an already committed order or returns UNKNOWN; it never dispatches placement. When the original review identity remains available, the UI checks this path before the existing outcome recovery after a lost response and does not fall back to an unrelated recovery record if the identity is unavailable. Older recovery records without a review binding retain the existing recovery path. | Cross-process synthetic acceptance passed for read-only retry before and after restart, an authenticated other account, and exactly one persisted order. The complete transaction runner remains PARTIAL_PASS. Browser acceptance, broader failure cases and independently durable disaster-recovery evidence remain; older restored databases may lack committed operations. |


The synchronized two-process synthetic counterfactual review race passed with
one approved budget-change commit, one rejected stale approval, and no cart or
order mutation. This bounded acceptance does not prove all counterfactual races.

## Natural city-comparison wording

| Requirement | Status and verification | Remaining completion gate |
|---|---|---|
| R39-CITY-CONVERSATION | PARTIALLY_IMPLEMENTED: `genie.chat` recognizes additional unqualified requests with polite prefixes and a trailing please. The existing city graph, authoritative verification, draft-protection checks and non-authorizing review flow remain in use. The connected synthetic HTTP/MCP test `test_city_comparison_accepts_natural_unqualified_requests` checks three natural forms, unchanged cart state, and that a request with an extra budget does not enter this unqualified route. Three existing connected city and review tests also passed. | General interpretation of additional constraints, live-model behavior, organizer accuracy, desktop/mobile browser acceptance and larger product workflows remain unverified by this change. |

The protected 40-case organizer diagnostic remains 22 successful and 18
indeterminate; absent an observable candidate, preview or other required
condition, its evidence cannot identify the underlying cause for every case.
The latest operator Groq and browser runs were not found and are not claimed.
All earlier enterprise, safety and research completion gates remain binding.

## Private task diagnostics and operator acceptance continuation

| Requirement | Status and scope | Remaining completion gate |
|---|---|---|
| R39-ORGANIZER-DIAGNOSTICS | PARTIALLY_IMPLEMENTED: `genie.call` records opt-in, allowlisted MCP transport names and statuses; `execute_tool` can record aggregate post-MCP filter categories. `organizer_tasks.safe_observation` records bounded returned-candidate counts, source coverage, review-event presence and question presence without retaining request or response text. The 40-case scripted diagnostic remained 22 success and 18 indeterminate. Of the 18, 17 only read the cart and one also searched; none returned an observable recommendation. Source-wide price, spice and allergen-list fields were present for 3,000 records and source availability was absent. | Record structured request interpretation where available and distinguish the full discovery pool from post-MCP filtering. Determine the relevance of questions and root causes through live evaluation or review; question presence is not correctness, and the scripted outcomes are not a live-model score. |
| R39-ORGANIZER-JUDGE | PARTIALLY_IMPLEMENTED: clarification scoring uses bounded request categories and leaves unsupported question relevance indeterminate. Synthetic judge test examples have been rewritten; organizer-derived files and the complete outgoing tree still require provenance review. | Independently review the entire publication candidate and evaluate clarifications and evidence-backed no-match results against a frozen contract without inflating successes. |
| R39-LIVE-PILOT | PARTIALLY_IMPLEMENTED: the operator's private summary records an intent-only live Groq review with the requested configured model and no observed mutation. The response interface did not report a model identity, billing or a saved source fingerprint. `operator_groq_pilot.sh` now records the supplied source fingerprint and selected mode, and can run the existing full synthetic flagship when explicitly selected. | Verify operator account access and billing, run and inspect the fingerprint-bound full pilot, then evaluate ordinary and organizer workflows with bounded authorized inference. |
| R39-BROWSER | BLOCKED: the local Bubblewrap runner could not initialize Chrome's sandbox; the separate pinned container preflight also failed to create Chrome's namespace. A sandbox-preserving disposable-VM option is documented in `DEPLOYMENT.md` but has not been provisioned or verified. | Run actual desktop and mobile acceptance in a compatible authorized environment; inspect screenshots and persisted state. |

No diagnostic record is authorization. Prior recovery restrictions, publication
holds, all Phase A–M enterprise work and the unavailable final red-team source
remain unchanged.

## Reviewed numeric-spice continuation

| Requirement | Status and supported scope | Remaining completion gate |
|---|---|---|
| R39-SPICE-CONTINUATION | PARTIALLY_IMPLEMENTED: after a previously reviewed combined request asks for qualitative spice, `genie.numeric_spice_continuation_review` accepts an explicit numeric answer through chat or the continuation control and creates a new revision-bound spice proposal. `proposals.apply` exposes an internal transaction-bound continuation fingerprint; only after explicit approval does Genie resume the original search. `frontend/app.js` provides numeric bounds and approval controls. Existing restrictions and the unchanged cart are preserved. | Connected synthetic tests cover continuation, numeric filtering, stale catalog change-and-revert, cross-session denial and existing remove-spice behavior. Broader wording, live-model acceptance, desktop/mobile browser acceptance and organizer task success remain open. |

The continuation does not establish a mapping from qualitative language to a
number. A customer must provide the numeric bounds and approve the reviewed
change; missing or zero listed spice data is not treated as a numeric match.

The operator subsequently supplied a full Groq flagship bundle bound to source
manifest `04027a47c17052fcea68e755862c17c431398be05812659008b5e7fbd8dac6ed`.
Its eight reported checks passed on synthetic data, including independently
verified allocation, reviewed repair, separate checkout approval and official
MCP SDK isolation/retry. The initial intent used live model interpretation;
allocation and repair used deterministic routing. The provider did not report
model identity or billing data. This evidence predates numeric-spice continuation
and does not establish live organizer or current-source browser acceptance.

`tools/operator_organizer_live.sh` prepares a private, paced and bounded Groq
organizer first-turn run after explicit account quota and billing confirmation.
It is not evidence of a completed live evaluation. Broader multi-turn live
workflows, constraint coverage and externally independent evaluation remain
required.

## Search refinement and multi-turn acceptance continuation

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-REQUEST-REFINEMENT | `request_intelligence.apply_draft_edits` resolves a draft's qualitative-spice question only after an explicit numeric minimum. `genie.search_continuation` passes numeric bounds into discovery and independently filters returned facts; missing numeric facts do not satisfy the bounds. A connected synthetic regression checks the 20-candidate boundary, owner isolation, review, explicit approval, one cart change and rejected duplicate approval. | Live-model and desktop/mobile acceptance; extend supported requirement types without weakening account restrictions. |
| R39-DIET-CONTINUATION | `FoodContinuation` and `proposals.narrow_order_constraints` support the existing eggetarian and unrestricted diet choices while retaining account restrictions. Unrestricted diet does not assert a meat requirement. The connected synthetic test verifies a vegetarian account is not weakened. | Broader live and browser workflows, including scoped meal constraints. |
| R39-REFINEMENT-UI | `frontend/app.js` exposes the search-draft editor from grounded results, including portion, diet, exclusions, numeric spice and ETA fields; these edit the draft, not the cart or account. | Actual accessible desktop/mobile browser acceptance remains blocked by the documented sandbox environment. |
| R39-MULTITURN-INDEPENDENT | `evals.clarification_multiturn` uses an independently specified synthetic catalog and authenticated application HTTP/MCP to check meaningful question categories, follow-up, authoritative constraints and persisted cart/order state. The bounded Groq operator runner requires explicit model, quota and billing confirmation. | Execute current-source live cases and complete organizer multi-turn evaluation; deterministic synthetic outcomes are not a live accuracy estimate. |

These additions preserve all prior requirements and unresolved recovery,
publication, deployment, browser, Phase A–M, and research gates. The missing
final red-team report remains a source gap.

## Organizer evaluation interruption handling

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-ORGANIZER-INTERRUPTION | `organizer_tasks.write_summary` atomically persists a private snapshot and fsyncs it before dispatch, marking the current case `in_progress` and later cases `not_attempted`. `tools.organizer_resume.reserve` selects only explicitly unattempted cases from a finalized matching source/archive/model bundle and uses a one-shot private snapshot claim. Focused synthetic tests exercise interruption, source matching and duplicate claim rejection. | Actual operator-run quota interruption and continuation; reconcile complete cross-batch denominators. This is not a global operation journal and cannot prevent separately initiated overlapping fresh runs. Missing and in-progress cases remain uncertain. |

## Customer retrieval of allocation evidence

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-RECEIPT-CUSTOMER-RECOVERY | The existing allocation review now displays the durable owner-scoped reference and links to a retrieval form in `frontend/app.js` and `frontend/index.html`. Retrieval uses `GET /api/genie/meal-intent/receipt/{receipt_id}` and displays captured-evidence verification, freshness and food subtotal. An actual synthetic HTTP regression checks creation, same-owner retrieval, other-owner denial, stale status and no item/order mutation. Evidence is unsigned and does not grant approval. | Desktop/mobile browser and restart acceptance; expand receipt coverage and establish independently managed signing/authenticity for the supported enterprise trust model. |

## Customer-selected hypothetical scenarios

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-SCENARIO-CUSTOMER | `frontend/app.js` lets a customer inspect dish unavailability, an explicit numeric price increase, or a restaurant closure for a verified allocation/repair proposal using `genie.inspect_repairability`. Scenarios remain hypothetical and non-authorizing, and use the proposal's supplied candidate pool. A connected synthetic HTTP test observed verified repair, no repair needed, and no verified repair respectively without cart, catalog or order mutation. | Actual desktop/mobile browser and live-model acceptance; expand comparison across customer-selected common scenario sets and broader catalog pools. Do not claim global resilience or probabilities. |
| R39-RECEIPT-INSPECT | Recovered allocation evidence can be expanded as JSON in the customer interface with a disclosure warning. Existing owner-scoped retrieval checks captured evidence but its digest does not establish authenticity or authorize a mutation. | Browser accessibility and independent external verifier/key-management acceptance remain open. |

## Customer-defined common scenario comparison

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-SCENARIO-COMPARISON | `frontend/app.js` exposes one to three customer-selected dish-loss, price-increase or restaurant-closure scenarios across up to three reviewed, independently verified proposal assignments. `proactive_repair.evaluate` rejects duplicate scenario identities so they cannot inflate coverage. `proactive_repair.compare` only ranks within the compared set when scenario applicability and evidence are comparable; the interface explains non-applicability, incomplete results and lack of approval. Connected synthetic HTTP verifies two baskets, three scenarios, hand-specified subtotals and outcomes, duplicate rejection and unchanged cart, catalog and order state. | Actual desktop/mobile and live-model acceptance, broader independent scenario oracle, and customer-selected scoped allocation pools. No global ranking or probability claim. |

## Provider observed-token admission

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-WORKFLOW-OBSERVED-TOKENS | An optional `TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT` is validated per chat by `workflow_context.Workflow`. Groq, its explicitly configured fallback, and direct OpenAI provider responses are checked before model-requested tools; reaching the threshold or missing provider usage stops subsequent dispatch. With this option, fallback after a failed call with potentially unreported usage is not attempted; a pre-dispatch open circuit may still fall back. Diagnostics emit only an allowlisted reason when a private collector is enabled. A synthetic authenticated HTTP/MCP test verifies no operation at the limit or with missing usage and one durable cart addition after a later limit stop, including restart. | This is an observed post-response threshold, not a hard pre-reserved token or billing cap. Failed or cancelled calls may have unreported usage; live-provider acceptance, durable workflow state, cancellation and cross-restart provider continuation remain unfinished. The account must still enforce its own quota and billing limits. |

## Cart-operation discovery and pre-dispatch provider admission

| Requirement | Actual scope and verification | Remaining gate |
|---|---|---|
| R39-CART-PENDING-DISCOVERY | `cart_lifecycle.list_pending` and `genie.pending_cart_operations` expose only the authenticated owner's unresolved primary-database cart-add operation identities. `frontend/app.js` offers an explicit check after sign-in; it never automatically replays an edit. Existing transactional `cart_lifecycle.reconcile` can report committed, safely fenced noncommit or unknown. Synthetic HTTP/MCP fault injection verified pre-dispatch failure and post-commit response loss, process restart, owner isolation, idempotent committed retry and persisted operation/outbox counts; a separate two-process write/reconcile race checked the serialization invariant. | Browser acceptance, broader operation classes, complete cross-process/provider workflow recovery and independent evidence after primary database loss. This journal is inside the primary database and is not disaster-recovery evidence. |
| R39-PREDISPATCH-TOKENS | Optional `TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT`, `TWIGGY_WORKFLOW_ESTIMATE_BYTES_PER_TOKEN` and `TWIGGY_WORKFLOW_RESERVED_OUTPUT_TOKENS` are applied by `workflow_context.Workflow` before Groq and OpenAI provider dispatch; configured output reservation is passed as the provider's per-response maximum. Missing prior usage fails closed when a limit is configured, and potentially unreported provider failures do not trigger automatic fallback. A synthetic HTTP/MCP test confirms rejection before the provider stub is called and no cart/order mutation. | Estimate uses serialized UTF-8 bytes and is not an exact tokenizer, prepayment reservation, aggregate cross-process quota, durable workflow budget or hard billing cap. Live provider, concurrent admission, process-failure and rate-limit acceptance remain open. |

## Provider attempt journal (primary database)

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | `durable_provider_attempts` records a workflow owner, session digest, recovery epoch, deadline, provider/model and resource reservation in the admitted primary SQLite database. `provider_orchestration.choose` commits `DISPATCH_POSSIBLE` before calling the adapter, then records response/usage transitions. SQLite write transactions serialize attempt limits and configured estimated-token admission across processes sharing the same workflow identity. Unknown or missing usage blocks further admission when an estimated budget is configured. No prompts, responses, credentials or model reasoning are stored. | This is not a durable conversational continuation: workflow identity is currently created per chat, there is no customer resume/cancellation API, lease, full revision binding, retention policy or independent evidence. A pre-dispatch crash and a dispatched request with lost response are indistinguishable. Database loss may remove the journal; provider billing is not capped. No exactly-once or disaster-recovery claim. Extend with an explicitly authorized continuation protocol and complete crash/revision tests. |

## Durable cancellation and tool-admission continuation

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Owner-scoped cancellation serializes with provider and supported MCP tool admissions in the same SQLite database. The customer can inspect recent requests and request that later admissions stop. A minimal tool-admission journal records tool identity and a bounded observed status, without arguments, prompts or provider response content. A tool admitted before cancellation may still execute; the interface tells the customer to check cart and orders. | Durable conversation resume, worker leases and fencing, independent operation evidence, all tool paths, actual browser acceptance and PostgreSQL remain open. An admitted operation with no response remains uncertain; no replay or noncommit is implied. The journal does not cap external provider billing or survive loss of the primary database. |

## SQLite lease and cart-add fencing continuation

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Migration `015_workflow_leases.sql` adds owner-scoped worker lease and cart-operation fence records. Provider-backed chats acquire a lease; renewal and subsequent admissions validate its worker digest, monotonic fencing token, workflow deadline, cancellation and recovery epoch. For version-bound identified cart additions, the stored fence is checked under the same SQLite transaction as the mutation; previously committed retries remain recoverable. Unresolved provider attempts and tool admissions block new corresponding leased dispatch. | This is not durable conversation checkpointing or general resume. Worker identities are process-local; no automatic lease takeover or customer resume is provided. Scoped lease checks cover the provider journal and identified plain cart additions only, not quantity changes, proposal application, checkout, cancellation, all database access or external merchant effects. Lease expiry does not undo an already committed operation. PostgreSQL and independent recovery after primary database loss are unverified. |

## Saved discovery checkpoint continuation

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Migration `016_request_checkpoints.sql` records owner-bound request references, draft/checkpoint revisions, current cart and meal versions, catalog generation/revision, recovery epoch and a conservative state fingerprint. Canonical search requirements remain in the existing expiring typed draft; no prompt, response, pending approval or candidate authority is copied into the checkpoint. Draft edits update checkpoint bindings atomically and, when a provider workflow is active, validate its lease. Signed-in owners can list, delete, or explicitly start a fresh search from a saved draft. Resumption reloads current policy and catalog facts, detects changed bindings, blocks unresolved cart/contract or linked mutating tool admissions, fails closed if linked workflow evidence is missing, and does not replay a provider attempt or restore an earlier approval. The existing draft-resume route applies the same checkpoint guard when a checkpoint exists. | This is discovery recovery, not arbitrary durable agent execution or a workflow state machine. The 30-minute draft TTL remains; expired data is hidden and can be purged by the owner in bounded batches, or is removed on creation of a later draft. Existing drafts created before the migration are not backfilled. Authenticated current-owner session authority is required, and a new login does not revive an old session. Provider uncertainty is reported rather than replayed. The recent-request control distinguishes a stop request, a finished stopped workflow, and an interrupted workflow that still needs outcome checking; stopping never proves that earlier effects did not occur. Clarifications must be answered through the current search; meal allocation, repair, checkout, ordering, comprehensive mutation fencing, provider continuation, full retention management, browser acceptance, PostgreSQL and independent disaster recovery remain open. |

## Customer recovery and opt-in interaction increment

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Migration `017_cart_edit_journal.sql` adds an owner-scoped SQLite journal for identified quantity changes and removals. `cart_edit_journal` binds request fingerprints and validates a recorded worker fence in the mutation transaction; committed effects are reconciled without repeating the mutation. The authenticated Genie cart route and pending-operation controls support these edits. A direct customer edit uses its own identity and does not require a provider-worker lease. Synthetic tests include separately killed processes after committed quantity change and removal, a competing-process admission barrier, and authenticated HTTP edit, restart, owner isolation and idempotent retry. | Worker-owned identified edits have a fencing primitive but are not yet wired through every agent/MCP mutation; proposal application, checkout, order cancellation, and general workflow continuation are not covered. The edit journal is in the primary database and is not independent disaster-recovery evidence. No claim is made about external merchant execution or exactly-once provider calls. |
| G2 preference memory | Migration `018_customer_preferences.sql` and `customer_preferences` provide signed-in owners with optional explicit cuisine, spice and food-subtotal ranking preferences. Revision checks prevent stale updates; deletion clears values while retaining a revision tombstone. `recommendation_assurance.verify` applies opted-in preferences only after existing eligibility checks, and an account control allows load, correction and deletion. | Learned preferences, consent controls over historical-order inference, full conversational integration, real browser testing and independent acceptance remain open. Preferences never replace dietary or allergen policy. |
| B1 voice | The customer interface uses supported Web Speech recognition and synthesis. Transcription is editable and requires explicit submission; playback and recognition can be stopped. Unsupported browsers retain text input. | Tests use mocked browser speech APIs. Actual microphone permission, playback, mobile browser and accessibility acceptance are not established. Voice does not authorize checkout. |
| B4 context | `contextual_intelligence` provides time-zone-labelled local meal periods and optional provider-reported weather with consent, validation and freshness. The customer interface displays informational context; `TWIGGY_WEATHER_OPEN_METEO_ENABLED=1` explicitly enables the fixed external provider, and sending coordinates requires customer action. | No live provider acceptance, contextual ranking, user preference persistence or restaurant-hours inference is established. The service makes no weather call by default and does not infer delivery effects. |

## Reviewed-change evidence and shared-planning increment

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Migration `019_proposal_operation_outcomes.sql` stores owner-bound committed proposal evidence in the same SQLite transaction as the reviewed cart change. The existing owner recovery route can return this evidence without replay. Internal proposal and order-placement calls may supply a worker fence checked in the mutation transaction. Synthetic tests terminate independent processes after committed repair and order placement. | Normal agent and MCP dispatch do not yet supply these optional internal fences. There is no general idempotent proposal replay, complete operation lifecycle, cancellation fence, external merchant guarantee or independent disaster recovery. Owner recovery reports missing evidence as unknown. |
| B3 group collaboration | Migration `020_collaborative_groups.sql` and `collaborative_groups` implement account-bound group planning, one-use hashed invitations, revocation, host-controlled membership, separate participant selections and locks, budget review, current policy checks, revision conflict handling, authenticated routes and customer controls. No group operation authorizes checkout. | Group checkout, participant-specific additional constraints, allocation/repair integration, retained group discovery, complete browser acceptance and external deployment remain open. Shared planning does not mean a shared order was placed. |
| G2 preference learning | Migration `021_preference_learning.sql` adds owner consent and reset cutoffs. When enabled, ephemeral signals use at most 100 uncancelled orders placed after consent and within 90 days; repeated dish IDs can affect recommendation order only after hard eligibility checks. Reset or withdrawal excludes earlier history. Explicit preference ranking has precedence. | No inferred cuisine or spice history, learned group preferences, live evaluation or browser acceptance. No inferred signal changes hard constraints. |
| B2 multilingual | `multilingual_draft` provides a bounded, non-authorizing provider-output adapter with exact message-span provenance, conservative ambiguity handling and canonical review-required draft data. Synthetic tests cover independently authored language examples. | The adapter is not yet connected to the live Genie provider runtime or customer review. Its validation does not prove semantic correctness; live multilingual acceptance remains open. |

## Integrated execution and customer-intelligence increment

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Genie assigns a fresh operation identity to a supported plain quantity change or removal under an active workflow lease. The official MCP path consumes a previously prepared owner-bound admission and validates its recorded fence in the SQLite mutation transaction. Independently authorized direct MCP edits remain available. Synthetic local MCP tests cover stale-worker takeover and owner-scoped recovery. | Proposal application, checkout and cancellation do not yet carry the workflow lease through the real dispatch path. No exactly-once external execution is established. |
| R39 transaction recovery | A synthetic application server was terminated after committed reviewed `clear_eta` and order operations but before HTTP response delivery. After restart, owner-scoped local recovery found the committed result and denied cross-account recovery. | HTTP crash acceptance for allocation, repair and cancellation; external merchant effects and independent primary-database-loss recovery remain open. |
| B2 multilingual | An explicit customer control invokes the configured Groq runtime with existing provider admission, lease, usage and attempt journals. A bounded structured interpretation is reviewed by the customer and saved as a non-authorizing owner-bound search draft under a transactional account/cart/catalog fingerprint check. Qualitative spice remains unresolved unless a minimum is explicitly reviewed. | Live Groq and browser acceptance remain open. Some reviewed budget, cuisine, dish-type and restaurant fields cannot yet continue through the existing fresh-search path and require the existing controls; correction and ambiguous details remain unresolved. This is not complete Hinglish acceptance. |
| B3 collaboration | Migration `023_group_requirements.sql` adds stable, participant-owned requirement identities and revisions. Authenticated members can review and edit their own additional constraints, which are composed with their current account and order restrictions when validating their selections. Other members do not receive the participant's private requirement values. | Group allocation, repair, shared checkout, independent group decision receipts and full collaborative customer acceptance remain open. No group checkout authorization is granted. |
| B4 contextual ranking | Customers may opt into a temporary cuisine rule for a local meal period or fresh reported rain. Server-held context expires within 15 minutes and is rechecked when ranking; weather must have consistent fresh provider data. Rules use listed restaurant cuisine and are applied after hard eligibility checks, without inferring dish properties, opening hours or delivery effects. The user can withdraw by submitting without a rule. | Live weather, desktop/mobile browser and broad recommendation-quality acceptance remain open. |
| G2 learned preferences | Consent-gated order-history signals can use cuisine and numeric spice captured in historical order snapshots, and bounded subtotal and dish-frequency evidence. New order snapshots capture listed restaurant cuisine. Explicit saved preferences take precedence; missing historical fields remain unknown and current catalog facts are not substituted. | Preference confidence, fuller correction and deletion controls, participant/group preference integration, live evaluation and browser acceptance remain open. |
| PostgreSQL pilot | `postgres_workflow_pilot` provides an isolated PostgreSQL workflow lease and reservation experiment; five synthetic tests ran on a real disposable PostgreSQL 16 server, including competing-process admission and SIGKILL after reservation. | This is not the application storage path and does not implement PostgreSQL commerce, group checkout, production migration, provider-wide quota or independent disaster recovery. See `POSTGRESQL_PILOT.md`. |

## V6 approval, provider admission and reviewed search integration

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| R39-PROVIDER-ATTEMPT-JOURNAL | Migration `022_approval_workflow_fences.sql` binds explicitly approved proposal application, spice-removal review and final checkout placement to a server-created approval-scoped workflow, owner, session and live bearer. The proposal or checkout mutation checks its stored lease and fence inside the SQLite transaction. Independent direct MCP approvals remain available when no Genie binding exists; a previously committed order can be recovered without a live lease. | This is a new approval-scoped workflow, not continuation of the earlier chat lease. Checkout preview, order cancellation and general durable conversation continuation are not covered. External merchant exactly-once execution is not established. |
| R39 provider admission | Migration `025_provider_shared_budgets.sql` supports optional persistent provider-wide estimated admission across workflows in the same SQLite database. Actual provider orchestration reserves under the SQLite write lock, counts in-flight estimates and reported usage, rejects conflicting process configuration, and retains uncertain reservations across process loss. | This opt-in lifetime estimate is not provider billing, a multi-database limit, PostgreSQL application support or an independently recoverable resource journal. Unknown usage blocks subsequent admissions under the shared policy; no unverified force-release path is provided. |
| B2 multilingual | Reviewed search drafts can retain and continue supported whole-order/per-item budget, cuisine, restaurant and dish-kind fields through the existing search and independent recommendation-verification paths. Missing budget scope requires clarification. Account-default budget and unresolved qualitative spice are not weakened. | General multi-turn Hinglish, per-person budget and group intent, live provider and browser acceptance remain open. |
| B3 collaborative allocation | The host can submit an explicit candidate pool for every member to `group_allocation.plan`. The existing bounded solver and an independent current-state verifier check participants' current constraints, locks, shared/individual budgets, catalog and revisions. Authenticated controls expose a read-only allocation and recheck. | Scope is explicitly up to four members and one dish per member, with at most 20 portions and caller-supplied candidate pools. Multiple existing selections return unsupported. Allocation is non-authorizing; group repair, checkout, order tracking and full collaborative acceptance remain open. |

## V7 reviewed group commerce and cancellation increment

These entries supersede the narrower V6 limitations above; they describe local synthetic acceptance, not production or external acceptance.

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| B3 collaborative ordering | Migrations `028_group_proposals.sql` and `029_group_checkout.sql` support bounded repair, independent current-state verification, explicit approval by each affected participant, host application, and a separately reviewed host-authorized simulated checkout. The checkout atomically stores a single local order, participant visibility and a pending local outbox record. Authenticated HTTP tests cover three accounts, changed requirements, stale and unauthorized approvals, a catalog disruption, a locked selection, and recovery after application-server termination following commit. | The domain remains bounded to four members, one selection per participant and 20 portions. Outbox delivery, decision-receipt integration, actual browser acceptance, independent primary-loss recovery and external merchant execution are not established. |
| R39 cancellation recovery | Migration `027_order_cancellation_journal.sql` binds identified cancellation to an owner, request and transaction-checked approval fence. Authenticated Genie dispatch and official MCP use the journal; owner-scoped reconciliation returns committed evidence without replay. A synthetic application server was killed after the cancellation committed and the result recovered after restart. | This is a local SQLite guarantee. Cancellation outbox integration, all operation types, general durable conversation continuation and independent disaster recovery remain open. |
| B2 multilingual evaluation | Independently authored synthetic English/Hinglish paired fixtures and separate held-out cases exercise validation of manually supplied interpretation drafts. | These fixtures do not measure a live provider, genuine multi-turn continuation or independently accepted multilingual accuracy. |

## V8 bounded multi-selection and recovery increment

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| B3 collaborative ordering | The existing allocation and independent verifier now accept several distinct selections for a participant. Participant budget and quantity are checked across their selections; review shows every item and affected participants must approve before application. Simulated checkout and recovery support the expanded basket. | Four total selection slots, 20 portions and one restaurant remain the supported bound. Larger groups, shared-dish attribution, group decision receipts and real-browser acceptance remain open. |
| J durable execution | Migration `030_group_outbox.sql` and `group_outbox` implement leased local group-order event projection with fencing, bounded retries and deduplication. A customer-visible authenticated status distinguishes pending, locally recorded and intervention states. Independent processes were killed at three local worker boundaries. | Only local group-order placement events are covered. Cancellation events, remote consumers, independent primary-loss durability and external exactly-once delivery are not established. |
| D and L independent recovery | A synthetic, self-contained laboratory deletes its own disposable primary, restores an older backup, finds a captured missing cart operation, rejects an older approval and keeps recovery admission fenced. | Same-host evidence can miss commits made before capture. No automatic reconstruction, external-effect recovery or production disaster recovery is claimed. |
| K observability | Actual HTTP requests produce bounded process-local duration and status aggregates, with optional privacy-limited structured logs. | Provider/tool traces, durable aggregation, OpenTelemetry, protected operational export and SLO measurement remain open. |

## V9 larger groups, local lifecycle events and clarification continuation

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| B3 / F / H | The existing independently verified group solver, reviewed proposal and checkout paths support up to 20 slots and 20 portions. A five-account synthetic authenticated HTTP journey and a twenty-account local reviewed checkout exercise the larger bound. Bounded search is not globally optimal; repair matching reports its scope. | One restaurant, at most 20 portions, no shared-dish attribution or collaborative receipts. Larger groups, multi-restaurant commerce and independent browser acceptance remain open. |
| J | Migration `031_order_lifecycle_outbox.sql` creates local ordered placement and cancellation events atomically using SQLite triggers. Fenced local workers, bounded retries, deduplication and owner/participant status complement the separate group-placement projection. | No remote consumer, scheduler, cross-system exactly-once guarantee or independent primary-loss durability. |
| J / M4 | Saved clarification can be explicitly corrected under a fresh session-bound lease after process restart, with checkpoint CAS, current-policy checks, unresolved-operation guards and renewed review. A synthetic authenticated server SIGKILL test checks reauthentication, changed allergens, spice preservation and stale approval rejection. | This is not general conversation replay, automatic provider retry, group continuation or restoration of checkout authorization. |
| K | Actual provider orchestration and Genie MCP transport have bounded process-local latency and outcome measurements with opt-in structured logs. | No durable export, OpenTelemetry integration, billing metric, full correlation or measured SLO. |
| D | Explicit unsupported application storage selection fails closed before a normal database connection. | SQLite remains the application backend. PostgreSQL transaction boundaries and migration work are documented but not implemented or accepted. |
| D / L recovery | A disposable laboratory validates a fixed synthetic identified cart addition against captured pre/post state and reconstructs it after restoring an older backup; an incomplete later operation remains unresolved, and admission stays fenced. | Evidence is same-host, unsigned and captured non-atomically. This is not a general restoration path, independent failure-domain evidence or production disaster recovery. |

## V10 transactional authority, group evidence and saved reviews

| Requirement | Actual scope | Remaining gate |
|---|---|---|
| I / M3 / M5 | Covered direct MCP commerce operations and group membership, editing, planning and inspection validate a server-derived bearer fingerprint inside the applicable SQLite transaction. Search/menu use authenticated snapshots. Tests include real MCP requests paused after middleware while another process revokes the credential. | Other manual HTTP and background paths require separate review. SQLite's write lock is the covered mutation boundary; no PostgreSQL or external merchant guarantee is established. |
| C / B3 | Migrations `032` and the group evidence module atomically capture private facts with applied group proposals and simulated orders. Authenticated members receive only aggregate verification summaries, checked against captured facts and linked local operation evidence. | No current-state freshness or authenticity is claimed. Evidence is unsigned, contains private policy facts in the database, and does not cover all planning, repair, cancellation or multi-restaurant decisions. Retention/deletion remains open. |
| J / M4 | Migration `033` saves bounded, server-observed references to independently checked recommendation choices. A fresh authorized session can recheck a saved review after restart, with no restored context, selection or checkout authority. | This is read-only continuation for one review state, not arbitrary conversation replay or live multilingual acceptance. |
| J provider usage | Authenticated owners can inspect recorded estimates, reservations, reported usage and unresolved usage without releasing the reservation. | Unknown provider usage cannot be authoritatively reconciled without a trustworthy attempt-to-provider-request binding and an audited evidence source. The estimate is not a billing cap. |

## V11 bounded integration work

See [the V11 work register](ENTERPRISE_V11_WORK_REGISTER.md) for the exact evidence, migrations and outstanding acceptance. The existing provisional requirement inventory is unchanged.

| Requirement | Implemented scope | Remaining gate |
|---|---|---|
| J / L | Opt-in minimal order lifecycle evidence references are exported by the actual fenced local outbox; migration 034 prevents acknowledgment without a recorded export once enabled. A synthetic worker is killed after export and recovered. | Independent storage, complete evidence, generalized reconstruction, primary-loss acceptance and production recovery remain open. Separate writes have an unavoidable evidence-loss window. |
| C / I / B3 | Migration 035 and the authenticated receipt route support participant-requested logical deletion of shared group receipts, with an explicit customer warning. | Physical deletion from WAL, free pages and backups is not established. Alternative, conflict and cancellation receipts and broader collaborative acceptance remain open. |
| A / B / E / B2 | The actual metered Genie multilingual review can propose follow-up changes to an existing request draft, with explicit review, revision CAS and account/cart fingerprint revalidation. | Mocked-provider tests do not establish live multilingual accuracy, unrestricted multi-turn conversation, browser acceptance or checkout authority. |
| D | A transaction call graph and fail-closed backend-selection tests document the PostgreSQL integration dependency. | Application storage remains SQLite; no actual PostgreSQL application journey was completed. |

## V12 bounded application integrations

See [the V12 work register](ENTERPRISE_V12_WORK_REGISTER.md) for exact integration and acceptance boundaries. The 226-cluster provisional inventory is unchanged.

| Requirement | Implemented scope | Remaining gate |
|---|---|---|
| D / I / J | PostgreSQL-backed application routes and official MCP discovery, menu and cart addition use one transactional identity/catalog/cart domain with row-lock authority and epoch checks. | The catalog is synthetic; workflow leases, independent recovery, checkout and other application domains are unsupported. |
| J / L | Opt-in identified-cart evidence capture and fenced worker export support a narrow same-host synthetic add/set/remove reconstruction laboratory. | No independent storage proof, complete evidence, automatic safe admission or production disaster-recovery claim. |
| C / B3 | Group checkout preparation captures a non-authorizing, historically verified receipt with existing participant inspection and deletion controls. | Shared dishes, multiple restaurants and comprehensive decision receipts remain open. |
| K | The existing provider/tool measurement path supports opt-in bounded OpenTelemetry API metrics and provider spans. | SDK/export configuration, actual export, distributed correlation, wider lifecycle coverage and measured objectives remain open. |

## V13 bounded commerce and continuation

See [the V13 work register](ENTERPRISE_V13_WORK_REGISTER.md) for exact source and acceptance; the provisional requirement inventory is unchanged.

| Requirement | Implemented scope | Remaining gate |
|---|---|---|
| D / I / J | Direct authenticated PostgreSQL MCP cart edits, simulated preview/placement/tracking/cancellation and transactional pending lifecycle records. | Workflow-owned authority, external recovery, catalog import, current-order controls, delivered outbox and full Genie remain open. |
| J / L | Indexed cart evidence export and primary-independent coverage inspection detect observed gaps while retaining unknown tails. | Unsigned, same-host, no consequential-operation reconstruction beyond cart edits or independent disaster-recovery acceptance. |
| B3 / C / F / H | Host-opted multi-restaurant simulated group checkout, independently checked participant allocations, atomic local child partitions and captured receipts. | Shared-dish portion splitting, external merchant transactions, independent child cancellation and full-scale benchmarks remain open. |
| A / B / E / J / B2 | A customer-reviewed multilingual request draft can be reauthenticated and revalidated after restart without restoring approval or replaying provider calls. | Test uses a synthetic metered provider, not live-model accuracy or arbitrary conversation continuation. |
| K | Optional pinned OTel SDK exports bounded HTTP/provider/MCP spans to an explicitly authorized private local file. | Remote exporter, metrics export, broad lifecycle correlation and measured objectives remain open. |

## V14 bounded transactional and recovery integration

See [the V14 work register](ENTERPRISE_V14_WORK_REGISTER.md) for the actual implementation and remaining acceptance. The provisional 226-cluster inventory and all earlier workstreams are preserved.

| Requirement | Implemented scope | Remaining gate |
|---|---|---|
| D / I / J | PostgreSQL profile changes and bounded current-order restrictions are revalidated inside the existing direct MCP commerce domain. SQLite identified manual edits now revalidate their server-derived bearer at journal and mutation boundaries. | PostgreSQL workflow-owned Genie, canonical catalog import and full cross-path authority coverage remain open. |
| J / L | Optional Ed25519 authentication covers existing reconstructable cart evidence and committed order event references, with bounded rotation and historical verification. | Order/proposal post-state reconstruction, independent storage and evidence completeness remain open; the unknown tail is not inferred. |
| B3 / C / F / H | An actual three-account multi-restaurant disruption/repair/approval/checkout path is checked, and applied-proposal receipt change totals are independently recomputed. | Shared portion and cost splitting, partial child cancellation and general optimality remain open. |
| K | Explicitly enabled local OpenTelemetry metrics and traces include bounded request, provider, MCP, cart-reconciliation and outbox measurements. | Full distributed correlation, remote collection and measured SLOs remain open. |

## V15 organizer-focused integration

The [V15 organizer acceptance matrix](ORGANIZER_V15_ACCEPTANCE.md) maps each requested organizer feature to its customer entry point, evidence and remaining acceptance. The participant-specific exact brief remains unverified; no restricted archive content is published. The A–M roadmap and provisional 226-cluster inventory remain unchanged.

| Requirement | Implemented scope | Remaining gate |
|---|---|---|
| M2 / M3 | Official MCP discovery and bounded planning handle unknown catalog ratings without inventing them; input bounds reject invalid search arguments. | Organizer-specific authoritative tool schema, live product and external HTTPS MCP remain unverified. |
| G2 | Consent-gated learning uses uncancelled delivered simulated orders, and budget affinity uses prospective whole-cart subtotal. Synthetic independent owner, reset and constraint cases check ranking. | Live model and browser recommendation-quality acceptance remain open. |
| B3 | Tab-scoped invitation handoff survives login reload; users can add discovered dishes and edit their own selections through the existing revision-checked group API. | Real multi-session browser acceptance and shared-dish portion splitting remain open. |
| B4 | Opt-in approximate device location is separated from weather consent; provider attribution is visible. A single synthetic-location Open-Meteo request returned a fresh observation. | Real-device, weather-driven ranking and applicable provider terms remain open. |

## V18 implementation continuity

The existing A–M roadmap and provisional 226-cluster inventory remain in
force. V18 adds: interrupted-chat handling with an authoritative cart refresh;
a host-facing shared-dish **quote** that independently checks participant
eligibility and allocates exact paise without modifying the basket; a fenced
PostgreSQL local order-event projection worker; and the provisional organizer
journey runner described in `ORGANIZER_V18_JOURNEYS.md`. These are bounded
vertical slices, not acceptance of their workstreams. Shared-dish portions,
execution, approval, checkout, repair and receipts remain outstanding; cost
weights are not verified serving sizes. PostgreSQL Genie parity, external
outbox delivery and independent disaster recovery remain outstanding. The
organizer scoring contract, live provider, real-device and external acceptance
remain open. No existing roadmap requirement has been removed.

## V19 workflow continuity

The A–M roadmap and provisional 226-cluster inventory remain in force. An
owner-scoped stream cancellation target now fences later admissions and the
customer interface warns that dispatched work may still finish. The organizer
journey runner supports explicitly grounded refinements and revision-checked
cart additions, quantity changes and removals, with independent source price
and constraint checks. Its score remains provisional.

A verified shared quote can enter the existing reviewed group proposal,
application, simulated checkout and receipt flow when allocations represent
whole purchased catalog units whose total equals the quantity. Participant
receipt inspection exposes only the requester's own captured attribution.
Sharing one purchased unit fractionally, arbitrary-weight checkout and
shared-specific disruption repair remain outstanding. PostgreSQL-backed Genie
now has a bounded authenticated unfiltered discovery and version-bound cart
path, including a fenced operation recovery mechanism; general provider chat,
checkout, durable workflow leases and complete PostgreSQL parity remain open.
These are scoped implementation results, not independent live or browser
acceptance. No earlier requirements are removed.

## V20 workflow continuity

The A–M roadmap and provisional 226-cluster inventory remain in force. A
group can review and approve one fractional shared selection, purchase its
quantity once, and inspect requester-scoped cost attribution. Checkout uses
exact paise, current constraints, explicit approval and an additional
high-value confirmation when applicable. A host can reconcile an uncertain
checkout without replay and cancel an eligible order. Local tests cover
multi-restaurant baskets, competing checkout and recovery, authorization and
conservation. This is currently limited to one active fractional selection
and at most 20 purchased units; shared-specific disruption repair, multiple
shared selections and authenticated reconstruction remain open. Weight is a
declared cost share, not a verified nutritional portion.

Customers can review a catalog-grounded replacement for a cart item and
explicitly save favorite dishes for ranking among eligible results. Guest
profile requirements are supplied by the customer, and an opted-in synthetic
location is derived from available catalog coordinates rather than a fixed
city. Targeted replacement search is bounded by the configurable
`TWIGGY_TARGETED_REPAIR_CANDIDATES` (1–1000, default 200); a bounded search
does not establish that no other eligible choice exists. Conversational
interpretation of all such corrections and comprehensive browser acceptance
remain open.

PostgreSQL Genie now connects explicit checkout approval, placement,
tracking, cancellation and fenced outcome reconciliation to PostgreSQL
commerce. General provider-driven Genie, canonical PostgreSQL catalog import,
workflow leases, broader reconstruction and external delivery remain open.
The implemented slices are locally verified, not independently accepted;
live-provider, browser, real-device and external deployment gates remain open.

## V21 workflow continuity

The A–M roadmap and provisional 226-cluster inventory remain in force.
Groq and OpenAI can request a revision-bound cart replacement review; a
customer must still inspect and apply a proposal. Ambiguous targets and
explicitly unresolved requirements leave the cart unchanged. Controlled
provider fixtures are not live-model acceptance. The organizer journey runner
also supports a source-grounded reviewed replacement and does not supply a
missing customer budget. Its scoring remains provisional.

Retiring a shared selection now preserves earlier checkout evidence. A host
can propose a replacement shared dish, affected participants can review and
approve their old and new shares, and the host can apply the replacement
atomically before checkout. Participants added to or removed from the share
must approve; unavailable former participants fail closed. The current path
still supports only one active fractional selection; participant withdrawal,
locks, multiple-selection checkout and their repair remain open.
Declared cost weights are not nutritional portion measurements.

An explicitly mapped JSON or CSV catalog can be imported into PostgreSQL,
with source digest and revision history. Replacing a catalog requires its
current source and revision, and invalidates stale previews. A running
PostgreSQL application and official MCP client were exercised against an
independent synthetic catalog. A configured Groq provider can propose a typed,
read-only PostgreSQL search, which is reviewed in chat before the official MCP
call; these request-specific filters are not saved to the cart. Identified SQLite cancellations of orders in
an enrolled backup can opt in to authenticated evidence export and fenced
reconstruction without replay. Later orders may still be cancelled, but
cancellations outside that backup produce a non-reconstructable coverage gap;
the unexported tail remains unknown and admission stays blocked. General PostgreSQL Genie edits, other providers,
workflow leases, broader consequential reconstruction and independent recovery
remain open. These are local implementation checks, not live or external
acceptance.

## V22 workflow continuity

The A–M roadmap and provisional 226-cluster inventory remain in force. A
combined shared basket can contain multiple stable shared selections alongside
individual selections and multiple restaurants. A complete basket review
binds current facts and requires all current members' approvals before atomic
application; checkout separately requires the host's explicit confirmation
and, above the applicable threshold, the exact high-value acknowledgment.
Costs are attributed in integer paise and each purchase is counted once.
Members inspect only their own share in the participant receipt. The current
resource limits are 20 shared selections and 20 total purchased units. All
members reapprove changes; shared-selection locks and participant-withdrawal
repair remain open. A former share holder who is unavailable to review blocks
repair rather than having their cost silently transferred.

Groq and OpenAI may propose reviewed quantity, removal and combined restriction
changes on SQLite; the customer applies the exact review. PostgreSQL has a
reviewed replacement transaction protected by a replacement-specific durable
lease, owner/session authority, expiry and a monotonic fence. Its catalog,
cart and profile are revalidated on application. General PostgreSQL
conversational editing, durable continuation across reauthentication and
workflow leases for other operations remain open.

An optional SQLite placement-evidence workflow captures an individual order
placement only when the cart, confirmation and relevant authority match an
enrolled backup. The operator may export and authenticate the evidence, then
reconstruct committed order, consumed confirmation and cart effects under a
recovery fence without replaying checkout. Other placements remain allowed
and create a non-reconstructable coverage gap. Lifecycle delivery remains
unresolved, admission stays blocked, independently unobserved tails remain
unknown, and cross-operation ordering and cross-host recovery are not
established. `python -m backend.placement_reconstruction_evidence --help`
describes the operator interface. Local synthetic checks do not establish
independent acceptance.

## V23 workflow continuity

The A–M roadmap and provisional 226-cluster inventory remain in force. A
participant in a combined shared basket may lock their own exact share,
selection identity, purchased quantity and attributed cost. Changing a lock
invalidates the existing basket review and checkout preview. A proposed repair
must preserve each lock or its owner must explicitly unlock it; removing a
locked basket or its lock holder is rejected. A host also cannot remove a
participant while that participant has a locked individual selection. Receipts indicate the requester's
own captured locks. The lock currently covers these facts together, rather
than offering separate lock scopes. A participant can voluntarily leave after
explicitly clearing their own selections and locks and after the group reviews
and approves a basket without their shares. The departure invalidates checkout;
remaining members must review again. Automated alternatives, forced-departure
repair, selective approval preservation and shared-basket optimization remain
open; the existing 20-selection and 20-purchased-unit bounds are unchanged.

PostgreSQL Groq interpretation can now prepare a reviewed quantity change or
removal using the existing owner/session-bound, fenced replacement workflow.
The customer explicitly applies the review; unrelated items and constraints
remain. The lease covers reviewed replacement and these reviewed cart edits,
not all consequential PostgreSQL operations. General PostgreSQL restriction
changes, other providers, reauthentication continuation and generalized
workflow authority remain open.

SQLite customers may explicitly save a review intent and later request a fresh
review of a cart edit, targeted replacement or combined restriction change.
The owner and current bearer are revalidated, current cart/catalog/profile facts
are checked, and no earlier mutation or checkout approval is replayed. Saved
reviews expire after 30 minutes; if the old proposal or its outcome cannot be
established, continuation fails closed. This is not general durable workflow
continuation and is not yet available on PostgreSQL.

An opt-in SQLite proposal-evidence workflow can authenticate and reconstruct
reviewed cart edits, replacements, recommendation selections and combined
restriction changes whose preconditions match an enrolled backup. Evidence is
explicitly exported to a private destination and can contain necessary order
restrictions. Other proposal applications remain possible and record a
non-reconstructable coverage gap. Reconstruction applies captured facts rather
than replaying a customer request, retains consumed approval state and leaves
admission blocked. Its per-stream ordering does not establish ordering across
cart, placement, cancellation or group streams; an unobserved tail remains
unknown. `python -m backend.proposal_reconstruction_evidence --help` describes
the bounded operator interface. Group reconstruction, automatic delivery
reconciliation and cross-host disaster recovery remain open. Local checks are
not independent acceptance.

## V24 — PostgreSQL saved-review continuation (partial)

The previous paragraph's PostgreSQL limitation is superseded for reviewed
quantity changes, removals and targeted replacements. A customer can save a
server-produced review intent, sign in again after logout or application
restart, and request a fresh review of current PostgreSQL facts. The old review
and its active worker are fenced under the authoritative cart and workflow
locks before a fresh review is created. A prior applied or indeterminate outcome
is not replayed. No earlier approval or checkout authority is restored. Legacy
reviews without server-captured intent cannot be saved; request a new review.
Only intent and necessary revision bindings are stored, not the raw provider
conversation. `TWIGGY_POSTGRES_REVIEW_CHECKPOINT_TTL_SECONDS` defaults to 1800
and permits 60–86400 seconds; `TWIGGY_POSTGRES_REVIEW_CHECKPOINT_LIMIT` defaults
to 64 and permits 1–256 per owner. Expired and closed rows are removed on the
next save by that owner. This is not general durable continuation.

PostgreSQL transaction-time authority coverage remains deliberately explicit:

| Operation | Current transaction-time authority | General workflow lease |
| --- | --- | --- |
| Direct cart add, quantity and removal | Recovery epoch, live bearer, cart version, operation identity and absent-operation fence | Not integrated |
| Reviewed quantity, removal and replacement | Recovery epoch, live bearer and session, cart/catalog/profile revisions, reviewed snapshot and fenced lease | Existing proposal-bound lease |
| Saved reviewed-change continuation | Current bearer and epoch, cart lock and original proposal/workflow lock; fences prior proposal before generating fresh review | Reuses original proposal lease; not a general lease |
| Profile restriction change | Current bearer and epoch, profile/cart locking and existing checkout reconciliation guard | Not integrated |
| Checkout preview | Current bearer and epoch, cart/catalog binding and checkout reconciliation guard | Not integrated |
| Explicit checkout approval and placement | Session review and checkout dispatch marker; placement transaction revalidates bearer, epoch, snapshot and single-use confirmation | Not integrated |
| Cancellation | Current bearer and epoch, owner-scoped order lock and optional operation identity | Not integrated |

External MCP callers do not provide internal lease tokens. The above direct
paths and the review paths have distinct authority mechanisms: unifying them,
PostgreSQL discovery/clarification continuation, automatic group repair,
forced departure, selective approval preservation, group reconstruction and
cross-operation recovery ordering remain open. Existing SQLite behavior and the
A–M roadmap, including the provisional 226-cluster inventory, remain in force.
Local synthetic checks are not independent provider or browser acceptance.

Focused local verification used an unfamiliar imported catalog and a
disposable PostgreSQL 16 database: seven continuation tests covered stale worker
fencing, changed facts, prior committed outcomes, owner and bearer isolation,
recovery epochs, logout and a real application-process restart. A separate
three-test SQLite saved-review regression passed. The HTTP journeys used local
simulated commerce, not an external browser or live provider.

## V25 — PostgreSQL Genie cart dispatch authority (partial)

Genie cart additions, quantity changes and removals now create a request-bound
lease in the existing PostgreSQL workflow journal before dispatching through
MCP. The authoritative cart transaction checks the current bearer and recovery
epoch, locks the cart and lease row, verifies the shared monotonic lease fence,
deadline and exact request binding, and records the lease outcome atomically
with the cart effect. Existing reviewed replacement and cart-edit workflows use
the same locked-lease validation. Migration 012 preserves the foreign-key and
identity invariant for existing reviewed proposals. A request's operation ID and
cart-version fence remain authoritative for duplicate and absent outcomes.

The internal lease is transmitted only on the Genie-dispatched call; ordinary
external MCP requests still use their existing direct-client authority and do
not need internal headers. Thus a direct authenticated client is not governed
by another request's internal lease. Logout revokes the bearer; reconciliation
uses the existing owner-scoped cart operation fence. A lease lasts at most 15
seconds and its workflow deadline is 60 seconds. The existing renewal operation
is available internally, but automatic renewal and customer cancellation of a
cart lease are not integrated. An interrupted dispatch needs cart-operation
reconciliation; it must not be assumed cancelled.

| PostgreSQL operation | Entry point and transaction-time authority | Lease, idempotency and recovery coverage |
| --- | --- | --- |
| Genie cart add, set, remove | `/api/genie/cart` → official MCP `add_to_cart` → `postgres_app_storage.add`/`edit`; live bearer, recovery epoch, catalog and cart locks | Shared request-bound lease and transaction-time fence; cart operation ID and version; existing absent-operation reconciliation fence |
| Direct MCP cart add, set, remove | Official MCP `add_to_cart` → same storage transactions; live bearer and recovery epoch | No internal workflow lease; operation ID, cart version and absent-operation fence remain available |
| Reviewed cart edit or replacement | `/api/genie/proposals/apply` → `postgres_replacements.apply`; owner, session, bearer, epoch and current snapshot | Existing proposal-bound lease, monotonic fence and committed-result replay |
| Saved review continuation | `/api/genie/cart-review-checkpoints` → `postgres_review_checkpoint.prepare`; current bearer, epoch, cart and source workflow locks | Fences old review before creating a fresh one; never replays a mutation or restores approval |
| Restriction changes | Official MCP `add_to_cart` restrict operation → PostgreSQL restriction transaction | Current bearer, epoch, version and checkout reconciliation guard; no common lease |
| Checkout preview and explicit approval | `/api/genie/preview` and `/api/genie/approve` → MCP and checkout marker | Current session review and confirmation snapshot; no common lease; existing dispatch reconciliation |
| Placement | Official MCP `place_order` → PostgreSQL placement transaction | Current bearer, epoch, single-use confirmation and exact current snapshot; existing checkout marker and reconciliation; no common lease |
| Cancellation | Official MCP `cancel_order` → PostgreSQL cancellation transaction | Current bearer, epoch, order lock and optional operation identity; no common lease |

Automatic group repair, departure repair, selective approval preservation,
authenticated group reconstruction and cross-operation recovery ordering remain
open. The current shared basket bounds remain 20 selections and 20 purchased
units. M1–M6, G1–G3, B1–B4, A–M and the provisional 226-cluster inventory remain
in scope. Local synthetic tests do not establish live-provider or real-browser
acceptance.

## V26 — Bounded shared-basket repair (partial)

The host can request a catalog-driven repair of an active combined shared
basket. The search retains purchased quantities and share weights, uses current
catalog and participant eligibility, checks the complete basket and locks, and
creates an ordinary revision-bound review. All participants must still approve;
application and checkout use the existing transactional paths. This searches
dish substitutions only: it does not alter individual selections, shares or
membership. It does not establish global optimality. At most 512 candidate
checks and 500 combined baskets are considered, and search completeness is
reported conservatively. An unavailable locked selection requires customer
action. Active-selection departure, selective approvals and automated changes
to individual selections or shares remain open. Existing 20-selection and
20-purchased-unit bounds remain in force.

V26 also extends the existing PostgreSQL Genie lease journal to preview,
placement and cancellation. Each internally dispatched request is bound to
its operation kind and arguments; the transaction locks and checks the lease,
current bearer and recovery epoch before creating the preview, placing the
order or cancelling it. Placement retains the existing customer review,
high-value approval, confirmation and dispatch reconciliation. Cancellation
retains owner-scoped order locking and operation idempotency. Direct external
MCP clients continue to use their established authority without internal lease
headers. The V25 authority matrix remains accurate for cart and reviewed
proposals; its preview, placement and cancellation rows are superseded for
Genie dispatch by this paragraph. Explicit approval remains session review and
checkout-marker authority, not a separately leased operation. Restriction
changes do not yet use the common lease. An interrupted cancellation still
requires order-status reconciliation; it is not automatically replayed.

Focused tests used synthetic catalogs and disposable local databases. An
unavailable shared dish was replaced in a three-account, multi-restaurant HTTP
journey with a participant lock, unanimous review, simulated checkout and
participant receipts. PostgreSQL tests rejected expired placement and
cancellation leases, changed arguments and revoked credentials, and exercised
successful placement, cancellation, direct MCP compatibility and the existing
cart lease path. Cross-operation recovery ordering and authenticated group
effect reconstruction remain unimplemented; independent stream sequence
numbers do not establish their order.

## V27 — Backup-bound group checkout reconstruction (partial)

An operator can explicitly enable, export and reconstruct eligible combined
fractional group checkout evidence with `python -m
backend.group_checkout_reconstruction --help`. Capture occurs in the checkout
transaction. Eligibility requires the enrolled backup to contain the exact
still-valid reviewed group checkout, matching confirmation and independently
verified basket facts. Checkouts outside that scope record a coverage gap;
they remain usable commerce operations but cannot be reconstructed by this
path. Evidence is bound to the backup and recovery epoch and authenticated by
the existing signing infrastructure. Raw backups and evidence remain private.

Reconstruction restores the committed parent order, deterministic restaurant
partitions, participant membership and historical attribution from the enrolled
backup and signed committed identifiers. It does not replay checkout or restore
fresh approval. The group closes, the old confirmation remains consumed, both
local delivery streams are fenced as `RECOVERY_DELIVERY_UNKNOWN`, and admission
remains blocked. The group-checkout stream requires its authenticated interior
prefix, but does not establish causal ordering against cart, proposal, placement,
cancellation or group mutation streams. An unobserved tail is unknown. Shared
basket application, repair, departure and group cancellation are not covered.
Local same-host loss simulation is not independent disaster recovery.

V27 shared-basket repair can create up to three distinct review choices by
default. The group interface displays each total and change count and opens the
existing participant-scoped review; all members still approve the chosen
basket. Applying one review retires the other combined-basket reviews bound to
the previous group revision. Candidate checks, combined-basket checks and
returned choices are configurable through `TWIGGY_GROUP_REPAIR_CANDIDATES`
(default 512, maximum 4096), `TWIGGY_GROUP_REPAIR_COMBINATIONS` (default 500,
maximum 5000), and `TWIGGY_GROUP_REPAIR_ALTERNATIVES` (default 3, maximum 5).
Existing review-capacity limits can reduce the number of choices. Bounded or
truncated search is not an infeasibility proof. These options still change only
shared dish identities: individual-selection repair, share changes, participant
departure repair, selective approvals and the existing basket-size limits remain
open. The local HTTP check is not real-browser acceptance.

## V28 — Selected cross-stream recovery and individual repair (partial)

`python -m backend.ordered_reconstruction --help` describes an opt-in ordered
coordinator for two existing authenticated streams: individual placement and
combined-group checkout. Both source policies must be enrolled against the
same backup before ordering is enabled, and their evidence must still match
the backup at enrollment. A hash-linked ordering entry is written in the same
SQLite transaction as each covered source effect and its evidence. Operators
export both source evidence and ordered evidence, then reconstruct ordered
entries in sequence. The coordinator authenticates the ordered prefix and
source references and delegates effects to the existing fenced reconstruction
handlers. A separate operator lock serializes coordinator calls; a post-effect
interruption can be retried through the handlers' idempotent verification.

This is **not** comprehensive unified ordering: cart edits, proposals,
cancellations, group mutations and other effects are not in this journal.
Legacy records do not gain ordering retroactively. Existing direct source
handlers remain available and do not enforce this coordinator's ordering.
The demonstrated cross-stream sequence uses independent operations whose exact
preconditions are already in the enrolled backup; a cart change that creates a
later review or checkout confirmation remains outside the existing handlers'
coverage. Source gaps block later ordered reconstruction, delivery remains
unresolved, the unobserved tail remains unknown, and admission remains blocked.
Local same-host loss simulation is not independent disaster recovery.

The group interface also offers current-catalog discovery for repair of saved
individual selections. It uses the existing bounded group solver, independent
verification, affected-participant approvals and transactional proposal apply.
It does not invent a selection for a member who has none. Candidate pools and
purchased units remain limited to the existing 20-item/20-unit solver bounds;
truncation is not evidence of infeasibility. An active shared basket becomes
stale after an individual change and needs a fresh combined review before
checkout. Automated combined individual/shared repair, share changes, active
selection departure repair, selective combined-basket approval preservation and
group-mutation reconstruction remain open. Local HTTP tests are not real-browser
or live-provider acceptance. M1–M6, G1–G3, B1–B4, A–M and the provisional
226-cluster inventory remain in scope.

## V29 — Recommendation explanation

Eligible recommendation cards explain matching request preferences, saved
favorites and preferences, consented order-history signals, and active context
rules using current verified candidate facts. Conditional candidates remain
explicitly conditional. This changes explanations only; ordering and hard
eligibility rules remain unchanged. Withdrawal or expiration excludes the
corresponding signals. Live provider, browser and external acceptance remain
outstanding, as do the implementation gaps above.

## V32 — Reviewed compound and shared-cost changes

Explicit bounded compound cart changes can be reviewed together, checked
against current catalog and order restrictions, and applied in a single
transaction after customer approval. Supported explicit requirement changes
only tighten the current order. Broader contextual or unsupported wording still
requires clarification; checkout approval remains separate. The new compound
proposal kind records a reconstruction coverage gap when proposal evidence is
enrolled; it is not reconstructable through the current recovery handler.

Shared-basket repair can propose bounded participant weight changes alongside
shared dish changes, retaining purchased quantities and locks. All members
must approve the exact reviewed basket before application. Search limits are
explicit and incomplete search is not proof of infeasibility. Simultaneous
invalid individual and shared selection repair, active-selection departure
repair, selective approval preservation and authenticated group-mutation
reconstruction remain open. The earlier A–M roadmap and preservation entries
remain in scope.

## V33 — Compound proposal recovery coverage

Backup-bound proposal evidence also covers an eligible committed compound-cart
proposal when the enrolled backup contains the exact unconsumed review and
matching preconditions. Recovery restores the recorded cart and tightened
requirements without replaying approval or reopening admission. Changes whose
reviews or preconditions are absent from the backup still record a gap; the
unobserved tail and cross-operation ordering remain unresolved. This does not
establish independent disaster recovery.

## V33 — Reviewed mixed-basket execution

The host can prepare a complete manually selected repair of individual and
shared dishes in one revision-bound review. Every current participant must
approve; a participant may revoke approval before application. Verification
uses a rollback-only hypothetical candidate and the existing checkout
verifier. Application changes the reviewed selections and derived shared
consent in one SQLite transaction, and checkout rechecks the original mixed
consents. Locks, purchased quantities and shared weights are preserved by the
customer interface. This does not grant checkout authorization.

Automatic mixed candidate generation, reviewed departure with active
selections, selective approval preservation and authenticated group-mutation
reconstruction remain open. This SQLite implementation does not establish
PostgreSQL parity or independent disaster recovery. Model-assisted compound
interpretation remains review-only and unsupported or ambiguous language
requires clarification. Local tests do not establish live-provider, browser
or external HTTPS acceptance.

## V34 — Recommendation name consistency

Current-catalog recommendation verification and independent recomputation use
the same Unicode-equivalent literal matching as MCP discovery for cuisine and
restaurant names. Explicit, learned and consented context ranking signals use
the same normalization for comparisons without changing stored preference
values or overriding safety requirements. Focused local verification does not
establish live-provider or browser acceptance.

## V34 — Automatic mixed-basket candidate discovery

The host can request bounded current-catalog alternatives for existing personal
and shared selections. Each candidate is checked as a complete mixed basket
inside the existing rollback-only independent verifier, then offered through
the existing unanimous, revision-bound review and atomic application. Existing
quantities, shared weights and participant locks remain fixed. Search limits and
truncation are disclosed; failure to find a candidate is not an infeasibility
proof and no checkout is authorized. A local multi-account, multi-restaurant HTTP
journey exercises disruption, review, approval and simulated checkout.
Selective approval preservation, real-browser acceptance and authenticated
group-mutation recovery remain open.

## V34 — Reviewed participant departure

A participant can request bounded reallocation alternatives before leaving an
active mixed basket. Each alternative preserves other participants' selections,
shared purchased quantities and locks, and requires unanimous revision-bound
approval before the host applies it. Departure remains a separate explicit
action. Remaining members must review the basket again before checkout. The
current shared-selection model requires at least two remaining owners; other
cases require an explicit customer decision. Search is bounded and does not
establish that every possible allocation has been considered. A local
three-account HTTP journey exercises repair, departure, renewed approval and
simulated checkout; external and browser acceptance remain open.

## V34 — Contextual cart references and voice interruption

A verified quantity edit can establish an immediate prior-turn cart reference.
Subsequent supported references require the same authoritative cart version
and an existing unique item; stale or removed targets require clarification.
The reference is not checkout authority. Voice recognition and playback now
interrupt one another, preserving finalized editable transcription and ignoring
late callbacks. Speech remains explicitly submitted by the customer. These
paths have local synthetic tests; live provider, real microphone, playback and
browser acceptance remain open.

Invalid incoming group-invitation fragments no longer revive an unrelated
pending invitation stored in the same tab. Valid invitation handoff and
sign-in continuity remain available. The focused test uses browser API
fixtures; independent multi-session browser acceptance remains open.

## V35 — Profile changes preserve selections for repair

Saving a profile that makes an existing cart incompatible retains its items
for review rather than deleting the basket. The cart remains ineligible for
checkout until repaired, and previous reviews are invalidated. A local
account-to-MCP HTTP journey verifies allergy tightening, the rejected stale
approval, removal of the conflicting item and a fresh preview. The PostgreSQL
profile path follows the same preservation rule; its updated path has not yet
been exercised against a live PostgreSQL instance.

## V35 — Bounded departure allocation search

Reviewed departure now explores larger weight changes and coordinated changes
across affected shared selections. Every proposed complete basket is checked
against the current constraints and still requires unanimous revision-bound
approval. Local tests cover two shared selections under a changed budget, a
participant-owned lock and the single-remaining-owner boundary. Search remains
bounded and does not prove infeasibility. Conversion to a single-owner item and
selective approval preservation remain open.

## V35 — Model cart references and conservative exclusions

A confirmed model-proposed cart edit can establish a next-turn reference only
when the customer's text uniquely names the edited catalog item. The reference
is bound to the authoritative cart version. Explicit negated model edits and
unreviewed exclusion wording are routed to clarification or restriction review
before model-proposed discovery or mutation. This is a conservative guard for
recognized wording, not proof of complete multilingual intent recognition.
Controlled-provider local HTTP and MCP tests do not establish live-model
accuracy or replace the independent checkout constraint checks.

## V36 — Context explanations and connected consent

Recommendation explanations identify the customer's active meal-period or
provider-reported-rain cuisine rule rather than only saying that a context
rule matched. A local HTTP-to-MCP journey with controlled rain verifies the
ranking change, exclusion enforcement, consent withdrawal and unchanged cart.
An opt-in connected journey at a synthetic coordinate also retrieved fresh
Open-Meteo conditions with no precipitation and verified that the rain rule
did not change recommendation ordering. It does not establish a live
rain-driven ranking change or browser acceptance.

## V36 — Reviewed single-owner conversion

When a departing participant leaves one owner of a shared selection, a mixed
review can convert that selection to the remaining owner's personal basket if
another shared selection remains. The review binds the original selection and
shares, preserves quantity, rejects protected locks and rechecks obligations,
constraints and budgets. All participants still approve before atomic apply;
departure and the remaining members' checkout review are separate actions.
Local database and multi-account HTTP journeys cover this path. Converting the
final shared selection and selective approval across changed reviews remain open.
An exactly identical pending review reuses its original approval and revocation
identity; this does not carry consent to a changed proposal.

## V36 — Evaluator-authored continuations

The connected evaluator labels independent organizer-seeded continuations
separately from organizer-source-only and synthetic journeys. It retains the
original constraints and checks intermediate recommendation/cart safety and
read-only side effects. These continuations are evaluator-authored, not
organizer-provided answers or official scores. Controlled-provider results do
not establish live-provider acceptance.

## V36 — Opt-in Groq response streaming

The Groq adapter can consume provider SSE incrementally when explicitly
enabled. Provisional text is identified as a draft; structured tool calls are
assembled and validated before use, and no new tool is dispatched after text
has been shown in that response. The stream has bounded frames, cancellation
and no automatic provider fallback. Local controlled-provider checks do not
establish actual Groq support, real-browser behavior or complete multilingual
interpretation. Buffered behavior remains available by default.
