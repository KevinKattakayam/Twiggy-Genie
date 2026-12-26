# Research-to-implementation traceability

The operator verified 345/345 before Phase A implementation. A bounded first
implementation now issues session-owned references, rechecks catalog and saved
policy facts and renders evidence-backed cards in a limited browse path. See
[the Phase A checkpoint](PHASE_A_CHECKPOINT.md) for boundaries and outstanding
acceptance. Research on independent verification and externalized state maps to
`backend/recommendation_assurance.py`; synthetic and mocked-provider tests are
in `backend/tests/test_recommendation_assurance.py`. Free-form recommendations,
arbitrary request constraints and complete conversational continuity are not
covered by this initial contract. The final competitive red-team report remains
unavailable locally; no claims are derived from it.

Phase A2 applies externalized request state and independent checking to the
existing reviewed-budget continuation. Its typed requirements are bound to an
expiring read-only context and checked against the prospective cart. This is
not general natural-language interpretation or an authorized cart-selection
flow. Spice and ETA ranking use known values only and do not prove optimality.
Connected and browser acceptance of this particular path remains pending.

For the current checkpoint, missing research sources, explicit architecture
decisions and phase-by-phase acceptance and migration gates, see the
[enterprise roadmap](ENTERPRISE_ROADMAP.md). Its 32- and 125-test offline
results do not replace the historical full regression or establish live or
deployed acceptance. Earlier chronological notes below are retained as
historical records and may describe superseded pending work.
The previously missing validation/optimization, product-strategy and plan (1)
files were subsequently found in the user's Downloads and reviewed; they have
not been copied into or cleared for publication in this project. A separately
identified final competitive red-team report remains unlocated.

The local research sources are `folder/Twiggy_Genie_Complete_Deep_Research_and_Enterprise_Blueprint.md` (advanced direction, Part I) and `folder/Twiggy_Genie_Research_and_Implementation_Blueprint.md`. This is a status of observed implementation, not a claim of novelty or release readiness.

| Mechanism | Implementation and observed behavior | Tests / evidence | Gap and priority |
| --- | --- | --- | --- |
| Revisioned scoped intent | `backend/commerce.py` persists cart version and order diet, allergens, budget, ETA and spice. `backend/proposals.py` fingerprints profile, cart and catalog. | `test_commerce.py` restriction, stale and concurrent proposal tests. | Partial: `backend/meal_intent.py` now persists owner-scoped slots, quantity, selection, locks and revisions; explicit edits advance cart version. Slot-level diet, allergen, subtotal cap and numeric spice requirements now persist with explicit slot provenance; diner identity, category, preference history and cross-client MCP access remain absent. |
| Verified whole-basket allocation | `backend/planning.py` enumerates up to four candidate slots, applies `commerce.snapshot` to each combined basket, and reports complete/incomplete search. | `test_planning.py` basket budget, unknown facts, bounded search. | Partial: slot quantities and IDs are supported in a read-only draft through `meal_intent.plan`; `allocation_verifier.py` independently rechecks current facts. Slot dietary, allergen, subtotal and numeric spice requirements are verified; Listed dish-class requirements are supported; broader categories, preferences and catalog revision tokens remain absent. `meal_allocation` proposals reverify and apply a reviewed assignment transactionally, bound to intent, cart, profile and catalog state; UI controls exist, but browser acceptance remains unexecuted. |
| Conflict diagnosis | `planning.plan_basket` reports observed rejection categories and search coverage. `frontend/app.js` displays them in proposal review. | Focused planner tests cover budget and incomplete search. | P1: categories are first rejection per candidate, not minimal conflict witnesses; no verified counterfactuals for multi-slot baskets. |
| Minimum-disruption repair | `planning.py`, `proposals.py`, and `frontend/app.js` rank bounded candidate baskets and require owner/state-bound proposal approval. | `test_planning.py` minimum change; `test_commerce.py` repair impact, stale catalog and concurrency. | P1: slot locks are persisted and unavailable locked slots require a decision in draft planning; meal_repair uses the accepted slot assignment, locks, bounded planner, independent verifier and existing proposal transaction; catalog changes are detected on explicit reconciliation/repair, not automatically pushed; global restaurant-change explanation remains absent. |
| Change-impact evidence | `proposals.repair_impact` derives quantity changes, preserved amounts, known deltas, saved constraints and search coverage from proposal snapshots. | `test_repair_impact_is_reviewed_and_stale_catalog_rejected`. | Meal repair includes slot before/after assignments, quantity, locks and scoped requirements, alongside existing cart-level impact; trigger details, plan revisions and original price/ETA may be unknown; The cart UI now shows slot summaries, allocation status and an explicit exit control; connected browser verification remains outstanding. |
| Scenario repairability | `evals/repair_benchmark.py` compares bounded synthetic disruptions. | Historical and expanded benchmark artifacts in `/tmp`. | P2: benchmark is not a per-basket optional assessment, and parameterized runs are not distinct end-to-end scenarios. |
| Decision-impact clarification | `backend/genie.py`, `budget_intent.py` and `food_continuation.py` guard recognized ambiguity and budget scope. | `test_genie_guards.py`, `test_budget_intent.py`. | P1: contextual reference resolution and decision-impact analysis remain limited. |
| Cross-client continuity | Authenticated cart and restrictions persist in SQLite, MCP tools read same state, checkout rejects stale snapshots. | `test_mcp_integration.py`, `test_commerce.py`; operator reports official SDK smoke. | P1: authenticated UI endpoints expose slots and reconciliation. MCP cart edits are checked against accepted allocations at preview/placement, but structured intent is not exposed through MCP and separate-client continuity remains unverified. |
| Evidence and safety | `policy.py`, `commerce.py`, `catalog.py` enforce diet, allergen, unknown data, availability and provenance; versioned checkout and recovery protect writes. | `test_policy.py`, `test_commerce.py`, `test_recovery.py`, `test_catalog.py`. | P1: source facts cannot establish kitchen cross-contact, live stock, actual delivery or fees. |
| Real model and diagnostic evidence | `groq.py`, `genie.py`, `evals/organizer_tasks.py` implement bounded tools and a private evaluator journal. | Mocked provider tests; prior pilot 1 success, 1 failure, 3 indeterminate. | P1: source collector is not session-bound or evaluator-correlated; the failure cannot be diagnosed from the retained pilot. |

Checkout reconciliation now runs inside preview and final placement transactions. A reviewed, version-checked exit removes the accepted assignment without clearing the cart or account/order constraints. Successful simulated placement retires the accepted assignment; idempotent confirmation retries remain supported. Connected browser and MCP verification of this new boundary remains outstanding.

The Groq chat path can propose typed slot edits and bounded batches for explicit review; ordinal or explicit slot references are checked deterministically, and only the user-facing apply endpoint invokes a revision-checked edit. Mocked handler tests cover multi-edit extraction and allocation/repair requests; connected transport, browser and live language performance remain unverified for this revision. The existing UI now supports basic slot editing and reviewed meal allocation/repair using the latest eligible recommendations. `tools/independent_connected_smoke.py` is a disposable, typed HTTP smoke; it does not test language interpretation or a browser.

The Groq path additionally supports a bounded batch of explicit slot edits and
shared order limits for user review, and read-only allocation/repair proposal
requests. Batches are validated before review and applied atomically only on
explicit confirmation. `test_meal_groq_workflow.py` exercises real Genie
handler functions and SQLite services with mocked Groq and mocked MCP
transport. It is not a network, browser, live-provider or general language
understanding result. Existing slot references in a multi-edit batch remain
conservative and can require separate turns; the catalog candidate search is
bounded to 20 per slot.

## Research source inventory and decisions

The workspace contains five of the eight requested source documents. The
validation/optimization report, hackathon product strategy, and plan (1) were
not found in the project research folder; their contents are not assumed.

| Local source | Contribution and current implementation/evidence | Decision and reason |
| --- | --- | --- |
| `Twiggy_Genie_Complete_Deep_Research_and_Enterprise_Blueprint.md` | Scoped intent, bounded basket search, independent verification and reviewed repair: `meal_intent.py`, `planning.py`, `allocation_verifier.py`, `proposals.py`; mocked handler workflow and service tests. | Partial: keep these mechanisms; slot-to-slot contextual interpretation and connected browser/live acceptance remain. |
| `Twiggy_Genie_Research_and_Implementation_Blueprint.md` | Evidence-backed constraints, checkout binding, bounded alternatives and injection-resistant authority: `policy.py`, `commerce.py`, `planning.py`, `genie.py`; focused policy and commerce tests. | Partial: retain verified protections; live tool interpretation and full counterfactual diagnosis remain unverified. |
| `Twiggy Genie MCP Architecture Strategy.pdf` | Eight MCP tools, backend authorization, confirmation-bound checkout and isolation: `app.py`, `commerce.py`; operator-reported official SDK smoke. | Partial: retain current SDK/SQLite implementation; external HTTPS acceptance remains blocked. The report's PostgreSQL and frontend replacement suggestions are deferred because no measured need justifies migration. |
| `Twiggy Genie research and build plan.md` | Persistent restrictions, explicit approval and nearest-miss review: `commerce.py`, `proposals.py`, `genie.py`; focused regression. | Partial: existing application implements selected constraints and reviewed changes; unsupported facts and full connected evaluation remain open. |
| `twiggy-genie-plan (2).md` | Order consent, cart restrictions, food-data uncertainty and untrusted merchant text: `commerce.py`, `policy.py`, `genie.py`; commerce and guard tests. | Partial: retain protections; do not claim cross-contact safety or resistance to every prompt injection. |

The catalog's listed `kind` can be required explicitly for a meal (for example,
`egg`), independent of a broader diet such as `eggetarian`; no ingredient or
cross-contact inference is made. This is a backward-compatible JSON field in
existing intent state and does not add a database migration. A mocked handler
workflow verifies the two-portion egg-class case; real model interpretation and
connected browser acceptance are still untested.

## Connected conversational acceptance checkpoint

`tools/connected_flagship_acceptance.py` prepares a fresh strict independent
catalog and exercises the running HTTP application, real official MCP SDK
transport and SQLite with a deterministic Groq response stub installed only
inside the disposable test server. Its assertions inspect intent, accepted
assignments, quantities, catalog facts, restrictions, cart and order rows. It
is an executable acceptance procedure, **not a passed connected result** until
its private `result.json` says PASS. The model stub is synthetic and does not
establish live language understanding. The locked selected dish is visible in
the intent review; names are catalog data and rendered as text.

`tools/browser_flagship_smoke.mjs` provides a separate desktop 1440×900 and
mobile 390×844 rehearsal against the same synthetic-only mock server. It saves
screenshots and structured results in a private operator-selected directory;
no browser evidence has been produced in the current sandbox. Existing typed
connected smoke and the operator's 288-test regression remain historical
operator-reported evidence, not results of this revision. Existing-slot ordinal
edits can be resolved together only when each clause identifies a distinct
meal/slot and an explicit absolute quantity; other references remain subject to
clarification. The remaining three research reports identified above have not
been supplied.

The operator's isolated connected mock-Groq run
`[private evidence directory]/result.json` reported PASS, including reviewed
intent, independently checked allocation, reviewed repair, reconciliation,
separate simulated checkout and official MCP SDK retry. This supersedes the
previous statement that connected transport was entirely unverified; it does
not establish live-provider understanding or external HTTPS readiness. The
subsequent desktop/mobile browser run produced twelve screenshots and two
persisted synthetic orders, one per user, but failed during Chrome profile
cleanup before a results file was written. Its final aggregate assertions are
not independently recoverable; browser acceptance remains pending. The browser
runner now separates functional and cleanup outcomes and awaits its child
process before bounded profile cleanup; focused lifecycle tests cover failure
and result persistence.

The later operator browser run `[private evidence directory]` completed
both viewport workflows, recorded one simulated order per viewport, zero page
errors, no overflow and successful cleanup. Its overall result remained FAIL
because two state requests returned 401. Existing evidence lacks request timing,
so those particular responses cannot be conclusively attributed to startup. The
frontend intentionally uses an unauthenticated state request to discover an
HttpOnly session; the runner now identifies only explicitly marked startup
probes following cookie clearing, while preserving failures for other 401s.
In-process synthetic-session handler tests and request-classifier tests pass;
a new connected browser run remains required to establish the final verdict.

The operator subsequently reported `[private evidence directory]` PASS:
desktop and mobile workflows, one simulated order per viewport, zero page
errors or unexpected requests, no overflow, screenshots and successful cleanup.
The connected `[private evidence directory]` and browser evidence use mocked
Groq and do not establish live language understanding. A separate
`tools/live_flagship_acceptance.py` now starts an unmodified Groq-backed server
and checks a bounded synthetic multi-meal, reviewed allocation, locked-slot
repair and separately approved checkout using persisted-state assertions. It has
not been run against Groq; its offline oracle tests do not establish live or
connected acceptance. The broader live safety suite and organizer evaluation
remain pending. Three requested research reports remain unavailable locally.

Private-journal checkpoint: the operator's 293/294 regression exposed an
umask-dependent test fixture, not an observed journal permission bypass.
`mkdir(mode=0755)` produced `0700` under umask `077`; the test now explicitly
sets and asserts the unsafe bits before checking rejection. The same focused
module passed 5/5 under both umask `077` and `022`. A sandbox full-suite attempt
reported 223 tests run with five loopback-socket setup errors and no assertion
failures; full laptop regression and live Groq acceptance remain pending.

The operator's first live Groq flagship at `[private evidence directory]`
used `openai/gpt-oss-120b`, produced an intent-turn response (2.226 seconds,
1713 input tokens, 502 output tokens), and stopped indeterminate because no
batch-review event was observed. Its privacy-minimized evidence does not retain
internal provider output, so the cause is not established. A conflicting
single-edit prompt instruction has been corrected independently of that unknown
cause. An opt-in intent-only synthetic diagnostic server now captures bounded,
allowlisted source events for one authenticated session; offline mocked tests
do not establish live acceptance. A new diagnostic live intent pilot and full
flagship remain pending.

The latest operator full backend regression before these diagnostic changes was
297/297 passed. The current revision passed 111 focused socket-independent
tests; a fresh full laptop regression is pending.

The live diagnostic `[private evidence directory]` subsequently established
that the model called `review_meal_batch` with nested requirements on
`add_slot`. The prior provider schema permitted that shape, while typed `Edit`
rejected it. Slot IDs and non-allowlisted allergen strings were redacted, so
the first historical rejection field cannot be established. The dispatcher now
normalizes the supported creation shorthand into existing typed operations,
generates IDs only for new slots when missing, and emits bounded rejection
categories. Offline synthetic tests exercise the handler and persisted-state
workflow; full regression and a fresh live intent pilot remain pending. The
latest operator full-suite baseline before this change was 302/302.

The operator's later live intent-only run at `[private evidence directory]`
finished without a tool call and asked about dish choices, based on sanitized
text; the model's reasoning and omitted text are unavailable. The backend
already supports unselected abstract slots. The provider-facing descriptions
now explain that abstract requirements can be reviewed before independently
verified dish allocation, without eliminating clarification of missing or
contradictory requirements. The intent-only oracle additionally rejects an
unrequested selected or locked item. No retry was added. Current evidence is
mocked and deterministic; a fresh full laptop regression and live intent pilot
remain pending. The protected operator full-suite baseline was 306/306 before
this change.

The operator's `[private evidence directory]` live intent-only run passed;
`[private evidence directory]` then stopped indeterminate at allocation
after approved requirements and a lock. The saved allocation response and
internal tool choice are unavailable, so the historical cause is not known.
The provider-facing context now identifies persisted requirements and exposes
an allowlisted saved constraint summary; the basket tool distinguishes
allocation, repair and reconciliation. An allocation-only runner prepares an
authenticated deterministic fixture, then independently checks a live proposal
before any cart mutation. Stage-correlated private diagnostics now support the
full three-chat journey. The fixture and mocked tests are not live allocation
evidence. Before these changes the operator's full suite was 309/309; the
current revision passed 154 focused tests, with full laptop and live acceptance
pending.

Operator evidence `[private evidence directory]` passed live allocation;
`[private evidence directory]` then passed intent and allocation but stopped
at repair with an unclassified provider error. The historical HTTP status and
provider code were not retained, so the cause remains unknown. New opt-in
metadata classifies future provider failures using HTTP status and recognized
codes without storing raw provider bodies. A repair-only live mode now prepares
an explicitly approved deterministic synthetic allocation and checks a live
repair review without applying it; the mode itself has not yet been run live.

The observed allocation `search_complete` values refer to separate scopes:
the planner exhausted its supplied bounded candidate pool, while proposal
construction independently verified one assignment and conservatively did not
claim a complete search. A synthetic regression checks both fields. No global
optimality claim follows. The operator's 312/312 full regression preceded these
changes; current full laptop and live repair acceptance remain pending.

After these changes, 157 focused socket-independent tests passed, including
MockTransport classification and synthetic repair-review checks. The live
repair-only mode, full flagship and current-revision full laptop suite remain
unexecuted here.

The operator's repair-only run `[private evidence directory]` ended
indeterminate when the model requested an affected slot despite the fixture's
catalog-confirmed unavailability. `[private evidence directory]` later stopped
at allocation; the saved record does not establish that model's reasoning.
The normal Genie path now uses a narrow explicit-action grammar and current
intent, cart, accepted allocation and catalog facts to choose existing read-only
allocation/repair reviews when prerequisites are unambiguous. It binds the
intent and cart versions, preserves explicit unaffected-slot requirements, and
leaves all application and checkout approvals separate. Unsupported or risky
requests remain on the interpretation/clarification path. Review and evaluator
records distinguish deterministic workflow routing from model-selected tools.
The operator's 315/315 full regression and earlier live stage passes predate
this change; new connected, browser and live acceptance remain pending.

The current state-aware routing revision passed 169 focused socket-independent
tests, including explicit-action grammar, stale revision rejection, guarded
new constraints, model-versus-deterministic provenance and a mocked handler
journey. This does not supersede the operator's historical 315/315 full suite
or establish current connected, browser or live acceptance. The protected
315/315 result and earlier live model-selected allocation remain unchanged.

Read-only synthetic evidence inspection confirmed that the repair-only fixture
had one catalog-known unavailable assigned slot and that the full allocation
fixture had persisted slots and an empty cart. The latest state-aware revision
passed 168 focused tests; these results do not replace the operator's earlier
315/315 full-suite evidence or establish current live acceptance.

The basket tool cannot encode arbitrary new free-form preferences. Consequently,
model-selected allocation/repair is guarded as well: if the original request
is outside the recognized explicit workflow grammar or contains unreviewed
constraints or ambiguity, Genie asks for clarification rather than discarding
that context. This conservative limitation can require rephrasing and does not
claim comprehensive natural-language understanding.
# Current release evidence

The operator reported 327/327 backend tests and a passing synthetic hybrid
flagship using live Groq for intent interpretation and deterministic routing for
allocation and repair. This is one synthetic workflow, not a general live-model
reliability claim. Current-revision browser, broader live safety, organizer
live evaluation, external MCP and deployment acceptance remain pending. See
[the historical release-readiness record](FINAL_RELEASE_READINESS.md).
