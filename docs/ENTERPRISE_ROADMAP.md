# Enterprise architecture and research traceability

Status: target design, not a claim that the proposed platform is implemented
or production certified. The first bounded Phase A implementation is described
in [the Phase A checkpoint](PHASE_A_CHECKPOINT.md); full acceptance remains
pending. The single-service SQLite system and eight mandatory MCP tools remain.
Proposed capabilities must pass their own acceptance gate.

## Sources and evidence boundaries

* **Deep blueprint**: `Complete Deep Research and Enterprise Blueprint` (private research source, not distributed), especially A5–A10 and A13–A14: typed intent, bounded allocation, independent verification, repair, scenario analysis, conflict diagnosis and evaluation.
* **Implementation blueprint**: `Research and Implementation Blueprint` (private research source, not distributed), especially sections 5–11: policy evidence, conservative alternatives, version-bound checkout and reliability evaluation.
* **Build plan**: `research and build plan` (private research source, not distributed): MCP contract, authority separation, persistent constraints, checkout and privacy.
* **MCP strategy**: `MCP Architecture Strategy` (private research source, not distributed): typed tool interface, backend authorization, failure scenarios and consent boundaries. The extracted document is design input, not independent proof of its claims.
* **Plan 2**: `twiggy-genie-plan (2)` (private research source, not distributed): consent, account ownership, unknown food facts and untrusted input.
* **Validation/optimization**: Twiggy Genie Validation and Optimization (private research source, not distributed): prior-art and patent assertions, proposed exact/lexicographic solvers, FastDiag, synthetic benchmark claims, provider budgets, and concurrency/failure tests.
* **Product strategy**: Twiggy Genie Hackathon Product Strategy (private research source, not distributed): tri-state data and consent, competitive threat analysis, reviewed repair, provider/hosting and repeated-run evaluation recommendations.
* **Earlier plans**: plan (1) (private research source, not distributed) and plan (private research source, not distributed): source-of-truth authorization, profile constraints, tool contract and bounded user decisions. These are separate files, not assumed identical to plan (2).
* **Project inventory**: [research decisions](../RESEARCH_DECISIONS.md), [traceability](RESEARCH_TRACEABILITY.md), [architecture](../ARCHITECTURE.md), [final readiness](FINAL_RELEASE_READINESS.md), and [publication manifest](PUBLICATION_MANIFEST.txt).

Five research files were found in the project; four additional distinct files
were found in Downloads and read without copying them into the project. The
separately described final competitive red-team report was not found by name
in the inspected project, Downloads or Documents locations; neither of the
newly found reports is assumed to be that missing final report. Validation/
optimization itself discusses QuickXplain, FastDiag and a threat/benchmark
section. Existing
research files contain historical assertions about versions, products, effort,
and prior experiments; they are hypotheses until independently verified.
There is no claim of first invention, global optimality, or certified security.
The Downloads links are private, machine-specific references and must be
removed or separately authorized before publishing any documentation.

## Existing implementation inventory

| Boundary | Current implementation | Status and important limit |
| --- | --- | --- |
| MCP and identities | `backend/app.py`, `accounts.py`; official SDK tools for search, menu, cart, preview, placement, tracking and cancellation | Eight-tool interface and user ownership exist; external HTTPS/OAuth interoperability is not established. |
| Food and catalog | `catalog.py`, `policy.py`, `eta.py`, `commerce.py`; explicit unknowns and strict or simulated-listed availability | Cross-contact, real stock, meal categories, fees and delivery cannot be invented. |
| Ordinary conversation | `genie.py`, `demo_intent.py`, `food_continuation.py`, `budget_intent.py` | Filtered structured candidates and narrow deterministic allergy/cuisine paths exist. Free-form model prose is not universally grounded. |
| Meal intent and allocation | `meal_intent.py`, `planning.py`, `allocation_verifier.py`, migrations 010–012 | Revisioned slots, locks, bounded search and independent allocation check exist; status and proof are scoped to the evaluated pool. |
| Repair and approval | `proposals.py`, `commerce.py`, `contract_recovery.py`, `recovery.py` | Reviewed repair evidence, cart-bound approval, step-up, idempotent confirmation and unknown-outcome fencing exist. These are not proof of external human consent. |
| Runtime and evidence | `groq.py`, `genie.py`, `diagnostics.py`, `evals/` | Groq and OpenAI paths are not yet a unified fallback runtime. Private diagnostics are opt-in; no general verified decision receipt or production tracing exists. |
| Presentation and operations | `frontend/`, `deploy/`, `tools/mcp_smoke.py` | Existing browser flows and staging templates exist; current revision and external deployment need separate acceptance. |

## Research-to-implementation matrix

Each acceptance is a proposed gate, not an observed result. Release means
competition candidate; extended means separately reviewed later development.

| Source / concept | Existing overlap; actual gap and proposed architecture | Correctness properties, dependencies, risk and measurable acceptance | Class |
| --- | --- | --- | --- |
| Implementation blueprint §§5,7; verified ordinary recommendations | `policy`, `app`, `genie` filter structured results; model prose can mention unverified items. Add an opaque candidate-reference envelope and render factual cards from reloaded records. | Owner, city, availability, diet/allergen, price, quantity, budget, spice/ETA and revisions must revalidate; unknown fails closed. Depends on catalog version and UI. Risk: suppress legitimate conversation. Acceptance: adversarial model references, stale catalog/constraints, mixed metadata and independent expected candidates; no unverified card or mutation. | Release candidate after independent review |
| Deep blueprint A9; bounded clarification | Budget and quantity follow-ups exist; no general multi-turn evaluator or decision-impact assurance. Introduce explicit scenario scripts with first-turn and continuation results separate. | Never fabricate user preference or approval; recorded user choices only. Depends on stable candidate contract. Risk: scripted behavior inflates scores. Acceptance: independent scenarios, no automatic checkout or budget bypass, explicit unresolved cases. | Release candidate if bounded and verified |
| Implementation blueprint §9; provider fault handling | Groq timeouts/classification and unknown-write recovery exist; no cross-provider budget or safe failover protocol. Design a provider adapter with capability manifest, per-call and turn deadline, resource budgets, circuit breaker and provenance. | No automatic replay after mutation attempted or unknown; reconcile persistent state first; respect retry-after. Depends on action ledger and provider-specific capability review. Risk: duplicate mutation or accidental cost. Acceptance: mocked timeout before/after write, unknown fence, no hidden retry/switch, explicit failure. | Extended; release retains existing behavior |
| Deep blueprint A7; decision/change evidence | `repair_impact` and verified proposal snapshots exist; receipts have no common versioned schema or independent read-only verification endpoint. Define a receipt envelope and verifier against authoritative snapshot/version. | Exact scope, unknown facts, objective/search completeness, authorization and transition must be explicit; a digest is not a signature. Depends on canonical serialization and retention model. Risk: stale or misleading evidence. Acceptance: tamper/staleness and independent replay tests; no sensitive raw text. | Extended |
| Build plan and MCP strategy; deployment and cross-client contract | Eight SDK tools, auth and SQLite transactions exist; no externally verified host/restart. Reuse staging templates and add no service. | HTTPS, Host/Origin, isolation, one worker, durable locks, restore, explicit approval and idempotency. Depends on authorized host, dataset permissions and repository eligibility. Risk: ephemeral storage and exposure. Acceptance: external SDK discovery/schema/auth/isolation, restart same-account order and browser checks. | Release gate |
| Deep blueprint A5/A10; intent assurance graph | Typed slot state, revision, locks and scoped requirements exist; stable requirement identities and dependency impact are partial. Add typed dependency edges only for observed invalidation needs, initially in SQLite JSON/relational state. | Ownership, hard constraints and locks cannot be lost; stale approvals invalidate deterministically. Depends on migration/version compatibility. Risk: scope drift. Acceptance: impact propagation, concurrent stale updates, migration and rollback tests. | Extended |
| Deep blueprint A6; exact or bounded optimization | Bounded Cartesian planner and independent allocation verifier exist. Add an exhaustive small-instance reference before evaluating an optional solver. | Distinguish proven optimal/infeasible, feasible unproven and unknown; quantify candidate-pool coverage. No global claim for truncation. Depends on intent/candidate contracts. Risk: unsound pruning or memory use. Acceptance: exhaustive differential tests and bounded 8 GB benchmark. | Extended |
| Deep blueprint A9; conflict diagnosis / clarification | Current rejection categories are not minimal conflict witnesses. Evaluate deletion-based diagnosis, QuickXplain and FastDiag against exact small-instance references, then produce explicit witness types. | Sufficient, inclusion-minimal, minimum-cardinality and weighted-cost are distinct; never propose relaxing hard safety. Depends on exact feasibility and unknown propagation. Risk: false minimality. Acceptance: exhaustive subsets, timeout/unknown cases, no forbidden relaxations. | Extended |
| Deep blueprint A8; repairability | Existing bounded repair and synthetic benchmark; no per-plan disruption scenarios. Add finite scenario replay against isolated snapshots, not production mutation. | Never invent probabilities; disclose unresolved, candidate coverage, quantities and locks. Depends on verifier and bounded planner. Risk: simulated metric mistaken for forecast. Acceptance: compare cheapest, preference and existing repair against exact small oracle; report feasibility, preserved quantities, time and memory. | Extended |
| MCP strategy; runtime action control | Auth and several guards are distributed across endpoints and tools. Specify a centralized policy decision API while retaining execution-time enforcement at each authority boundary. | Principal, owner, scope, revisions, limits and approvals always checked; no credential passthrough. Depends on threat model and compatibility tests. Risk: missed legacy path. Acceptance: deny/allow/approval matrix, cross-account and stale races, same eight tools. | Extended |
| Build plan/implementation blueprint; durable commerce | SQLite transactions, version fences and recovery exist; no PostgreSQL adapter or transactional outbox. Design durable state transitions and migrate only when measured use requires it. | No lost commits, duplicate orders or unfenced unknowns; safe rollback and reconciliation. Depends on authoritative transition model. Risk: destructive migration. Acceptance: crash/restart, concurrent replay, backup/restore, cross-backend contract tests before any migration. | Extended |
| Deep blueprint A14; reliability laboratory | Independent fixture, mocked and live runners, organizer task judge and repair benchmark exist; multi-turn/stability/fault matrices remain incomplete. Keep separate datasets and evidence classes; independently compute denominators. | Never weaken production for ablations; unknown and provider failure remain explicit. Depends on pinned fixtures and offline controls. Risk: shared oracle masks defects. Acceptance: seeded scenarios, baseline comparisons, adversarial and restart tests, reproducible CPU/RSS/latency. | Release evidence + extended laboratory |
| Validation/optimization §§5–7; solver comparison and quota-aware cost | Existing planner and repair benchmark are bounded; the report's claimed benchmark numbers are not evidence from this repository. Compare exhaustive and independent baselines, then instrument actual provider budgets; do not import its proposed model-rotation chain as a fact. | Unknown results and truncated pools remain explicit; provider availability, limits, retention and cost must be checked per account. Depends on oracle and safe runtime. Risk: overclaiming optimality or duplicate writes. Acceptance: reproducible comparisons with runtime/RSS, explicit outcomes and no unapproved fallback. | Extended |
| Product strategy; untrusted text and fee transparency | Existing policy filters, snapshots and user review cover part of the risk. Treat merchant text as data and report fees as unknown where no authoritative fee data exists; investigate display isolation and adversarial testing. | No invented GST, fees or ingredient facts; delimiters are not a security boundary. Depends on verified source data and policy layer. Risk: unsupported safety or price claims. Acceptance: injection attempts cannot change authority or permissions; subtotal/unknown fields remain truthful. | Release safety + extended evaluation |
| Earlier plans; confirmation and source-of-truth ownership | Existing owner-bound confirmations and reviewed approval implement much of the intent. Preserve direct MCP and browser trust boundaries; do not equate token possession or preview generation with a human approval. | Same-owner retry is idempotent; stale or cross-owner action denied; unknown outcome remains fenced. Depends on current transaction model. Risk: false assurance to external clients. Acceptance: explicit UI approvals, direct-client authentication and crash/replay tests. | Release gate |
| MCP strategy; observability, interoperability and security | Private diagnostic primitives and pinned lockfile exist; no unified production trace, SBOM or tested external commerce conformance. Add opt-in telemetry and protocol-neutral domain interfaces only after threat model. | Redact credentials, prompts and sensitive profiles; no invented SLO compliance; no unrelated credential passthrough or real payments. Depends on retention, auth, threat model and versioned contracts. Risk: data leakage or protocol incompatibility. Acceptance: secret/PII fault injection, bounded retention, external interoperability and dependency scan/SBOM. | Extended; release uses current diagnostics |

## Target architecture and trust boundaries

```mermaid
flowchart LR
    U[Authenticated user] --> UI[Chat and review UI]
    UI --> I[Typed interpreter proposals]
    I --> V[Candidate and intent verifier]
    C[Authoritative catalog and policies] --> V
    V --> R[Read-only evidence and deterministic cards]
    V --> P[Bounded allocation and repair]
    P --> IV[Independent allocation verifier]
    IV --> A[Version-bound user review]
    A --> M[Stable eight-tool MCP boundary]
    M --> T[Transactional commerce and recovery]
    T --> E[Privacy-safe decision evidence]
```

This is a target logical decomposition, not a new service topology. The actual
system already has components with similar responsibilities; the future
contracts below must be independently verified before switching traffic.
The model can propose identifiers and interpretations, not facts, policy,
approval or transaction results. MCP callers remain separately authenticated;
no transport session is a principal.

### Phase A first candidate-reference contract — proposed, not implemented

The model may request up to a bounded number of candidate IDs obtained from a
specific server-issued search result. A typed proposal contains only candidate
references, requested quantity and an opaque search context reference; it must
not carry names, facts, prices, safety labels or a model-authored eligibility
verdict. The server binds the context to owner, cart/intent revision, profile
and catalog fingerprint and expiry. Before presenting or acting, it reloads
canonical facts, checks current city, restaurant/dish availability, diet,
allergens including unknown, quantity, whole-order and item budgets, numeric
spice and ETA when applicable, and produces explicit VERIFIED, REJECTED,
UNKNOWN or STALE outcomes. Verified cards use deterministic server-rendered
facts and disclose cross-contact/stock/ETA uncertainty; the model's free text
cannot attach unverified factual claims to them. Clarification is required for
ambiguous identity or material missing constraints. No card authorizes a cart
write, and mutation repeats verification transactionally. The existing
`allocation_verifier` can inform policy but is not assumed sufficient for a
single-item recommendation; independent fixture assertions and a distinct
verification path are required. Add no public raw trace or medical profile.

Acceptance before implementation: independently authored catalogs with exact,
variant and mixed identities; missing/contradictory allergens; cross-city and
closed/unavailable entries; adversarial prose and IDs; changed profile/cart/
catalog between issuance and presentation; per-quantity budget and unknown ETA;
no surprise mutation; correct clarification; actual HTTP/MCP and desktop/mobile
checks. Preserve old clients via additive versioned fields, or explicitly prove
compatibility before changing an existing event. This is a substantial next
checkpoint, not established by the allergen patch.

### Phase B failover and Phase C receipt contracts — proposed

Provider adapters report provider/model identity and declared tool/capability
support, separate connect/completion limits and request/token budgets. An
orchestrator enforces a monotonic whole-turn deadline and bounded circuit
cooldown. Failover is an explicitly enabled operator policy; it may begin only
before a mutation was attempted, or after durable state reconciliation proves
no pending/unknown effect and the user has authorized continuation. A timeout
after a write or unknown result must never silently replay. Provider quotas and
privacy terms require account verification; mock all paths first.

A `decision_receipt_v1` would carry opaque decision ID/type, owner-scoped intent
revision and cart version, policy/catalog snapshot fingerprint, verified
constraints and candidate references, known objectives, unknowns, bounded search
scope/status, approval requirement and eventual transition reference. A separate
read-only verifier re-fetches authorized snapshots and recomputes outcomes. A
content digest detects accidental changes relative to a trusted comparison; it
is not a digital signature or proof of identity or non-repudiation. Define an
explicit threat model, trust anchor, retention and key management before claiming
any signed or tamper-evident properties. Never store hidden reasoning, raw
credentials or unrestricted profile text in the receipt.

## Phased roadmap and decisions

* **A — release-critical ordinary commerce.** Complete the candidate-reference
  contract and explicit bounded continuation only after the above tests. First
  checkpoint is the already-implemented cross-city allergen correction; retain
  first-turn historic outcomes. Dependencies: authenticated catalog state and
  current MCP. Gate: focused + full laptop regression, connected HTTP/MCP,
  desktop/mobile and separately authorized live synthetic checks.
* **B — provider continuity.** Threat-model write/unknown recovery, then build
  adapter contract and a mock-only second provider. Gate: fault injection across
  every action boundary, budget/deadline tests and no duplicate writes. No
  automatic production switching until separately approved.
* **C — decision receipts and focused UI.** Define v1 envelope, independent
  verifier and read-only owner-scoped access before adding compact cards,
  before/after repair views, locks, known budgets and unknown labels. Gate:
  stale/tamper/access and mobile/browser tests. Preserve current visual identity.
* **D — competition release.** Freeze a reviewed source tree, resolve missing
  manifest links, organizer sharing and repo eligibility, choose an authorized
  persistent HTTPS host, then run the external SDK/browser/restart/restore gates
  in [release execution](RELEASE_EXECUTION.md). No public deployment is claimed.
* **E — impact graph.** Add only demonstrated requirement identities/dependencies
  to the existing state with additive schema migration and compatibility tests;
  dual-read old state, back up and reconcile before rollback. Gate: stale
  revision, lock and impact propagation invariants.
* **F — hybrid optimization.** Start with exhaustive small-instance oracle;
  compare bounded planner, then assess a light solver only if needed. Version
  solver status and scope; do not migrate stored plans until both verify. Gate:
  objective/status differential tests and memory/time budgets.
* **G — exact conflict diagnosis.** Research QuickXplain/FastDiag against an
  exhaustive reference; include distinct diagnosis and relaxation labels and
  user-authorized negotiable-only options. Add read-only versioned evidence;
  unknown solver results cannot establish minimality.
* **H — repairability.** Replay bounded disclosed stockout, closure, price,
  restriction, quantity, budget and missing-evidence scenarios on copies.
  Compare existing, cheapest and exact baselines; no empirical probabilities.
  Gate: verified recovery and measured stability/runtime before UI promotion.
* **I — runtime control plane.** Introduce policy decision types in shadow mode,
  compare with current endpoint guards, then enforce only after complete
  coverage. Preserve legacy checks and MCP contract. Add scoped OAuth only
  after a real-client authorization threat model and compatibility proof.
* **J — durable infrastructure.** Specify the SQLite transition model,
  journal and crash tests first. A PostgreSQL adapter is optional and additive;
  dual-run isolated contracts and rehearse backup/migration/rollback before
  switching. Outbox only for a concrete external side effect.
* **K — observability.** Define redacted event schema, sampling, retention and
  SLI denominators; evaluate OpenTelemetry conventions before deployment. Gate:
  credential/PII leakage tests and recovery correlation; no SLO compliance
  claims without observation.
* **L — independent reliability lab.** Version fixtures and oracles; add
  bounded continuation, repeated-run variation, provider fault, injection,
  concurrency and restart experiments. Experimental ablations are isolated
  from production safety. Gate: reproducibility and explicit outcome coverage.
* **M — commerce interoperability.** Define domain ports for catalog, quote,
  authorization and order lifecycle; add simulator adapters before any external
  protocol. Gate: actual conformance tests, no credential passthrough, and
  separate security approval before live ordering or payments.

**ADR 1 — Existing core is authoritative.** Keep one service, SQLite, MCP and
current approval/recovery as release baseline; no rewrite for appearance.
Rollback: retain prior binary and reconcile outstanding operations first.

**ADR 2 — Separate model proposal from verified evidence.** Candidate IDs are
untrusted references. Deterministic verifier and presentation own facts; writes
revalidate. Rollout is additive and feature-gated until client tests pass.

**ADR 3 — No silent failover after attempted effects.** Circuit state and
provider budgets cannot override transaction fencing. Explicit continuation
follows reconciliation, not timer-based replay. Default remains no fallback.

**ADR 4 — Search claims carry scope.** Existing `FEASIBLE`, `INFEASIBLE`, and
`UNKNOWN` do not imply global optimality; exact-status extensions must name the
candidate set and proof conditions. Unknown data is not infeasibility.

**ADR 5 — Evidence is scoped, not signed by assertion.** Keep private journals
disabled by default. Any later receipt digest, signature and trust anchor are
separate concepts, each requiring a security and privacy review.

**ADR 6 — Release and research are separate.** Historical results retain their
original denominators; experimental algorithms never bypass production guards.
Missing research and dataset permissions remain explicit blockers.

## Checkpoint evidence — this execution

The four historical agent failures and controls were already investigated in
the previous checkpoint. The current source includes the parenthesized variant
guard, narrow cuisine/allergy route and corrected check-coverage label. The
original two organizer runs remain unchanged: 26 attempted, 25 completed,
7 success, 4 agent failure, 14 indeterminate and one timeout; historical results
are not reclassified. The three constraint-predicate cases and 11 reported
violation flags use different denominators. No organizer record was rerun.

This execution ran 32 focused allergen/ordinary/evaluator tests (0.84 s wall,
80,044 KiB maximum RSS) and 125 provider/policy/workflow/commerce tests (4.90 s,
74,916 KiB maximum RSS), sequentially, using mocks and synthetic fixtures. The
independent deterministic catalog evaluator separately passed 17/17 (0.08 s,
22,784 KiB maximum RSS).
No live model, full backend suite, HTTP socket/browser acceptance or deployment
was run. The existing 335/335 and previous live, connected and browser passes
are historical. The current revision still requires the full laptop regression,
connected and browser checks, and separately authorized targeted live checks.

A historical private source snapshot and acceptance backups were recorded outside
this release. They are not publication artifacts or evidence of a complete,
reviewed release or independently verified disaster recovery.
