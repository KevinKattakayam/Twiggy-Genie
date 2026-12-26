# Phase A2 work in progress

This is an incomplete implementation, not a frozen completion candidate.
The accepted Phase A1 revision is identified by the 132-file manifest SHA-256
`10c1c7a9931d21ed61b1dbb6d506b85533d60530e0a43792aad1e840017f8c52`.
The separately protected private source checkpoint must not be modified.

The request-intelligence module provides typed requirement records with scope,
source, revision and review status and a deterministic intersection for
supported diet, allergen, quantity, budget, spice and ETA requirements. Its
composition status describes whether the *requirements* are internally
consistent, not whether any candidate is eligible. It does not persist account
settings or authorize a cart mutation. The existing food continuation is bound
to this representation in session-owned recommendation evidence; its quantity
provenance remains unresolved. Issuing a new context increments the session
request revision and invalidates older references. The pre-existing catalog,
cart and intent state checks still apply. These session records are process
local and do not survive session replacement or server restart.

The compatible recommendations event can project independently checked
conditional candidates as explicitly conditional read-only cards. The public
interface still does not authorize their selection. Existing structured
eligibility evidence remains attached. Neither these cards nor general legacy
free-form chat imply universal factual grounding.

The ordinary natural-language parser, durable multi-turn request state,
reviewed constraint application, safe selection of constrained candidates,
reconciliation, comprehensive response boundary, dedicated connected and
browser acceptance, ranking comparison and end-to-end evaluation remain open.
In particular, the existing cart operation applies numeric spice restrictions
through a separate reviewed operation; adding a constrained recommendation
must not silently weaken or bypass that transaction boundary. This increment
does not establish Phase A completion or readiness for Phase B.

Validation after this increment: 58 focused request, recommendation,
continuation and commerce tests passed; the independent deterministic
synthetic catalog evaluation passed 17/17 and does not cover this new workflow.
The full sandbox regression ran 294 tests and had five socket-permission setup
errors. The automatic approval reviewer rejected a loopback-enabled rerun,
citing the risk that external HTTP activity in the suite could violate the
prohibition on live inference. No connected or browser acceptance was run for
this increment. No operator acceptance has been requested for this revision.

## Subsequent work in progress

An additive `commerce_requests` store now persists owner-scoped, expiring,
unreviewed request drafts. It uses stable random identities and monotonic
compare-and-swap revisions, rejects foreign or expired references, and never
changes profile or order restrictions. Existing constrained recommendation
contexts bind the stored draft ID and revision; draft edits invalidate their
references. Old browser contexts remain session-scoped and are not revived
across session replacement. Drafts can be reloaded by internal owner-checked
code, but a user-facing resume/refinement workflow is not yet implemented.

See [network audit](PHASE_A2_NETWORK_AUDIT.md) for the unexecuted operator-side
namespace runner and the distinction between mocked HTTP logging and live
network access. No Phase A2 freeze or acceptance is asserted.

The current bounded clarification policy chooses one decision-relevant
question for recognized request conflicts, quantity provenance, budget scope,
qualitative spice or unavailable meal category. It marks selection as blocked
and does not block read-only discovery. The recommendation interface displays
that question, but does not yet provide an answer-and-resume workflow.

On this increment, 65 focused request-store, request-intelligence,
recommendation, continuation, commerce and namespace-preflight unit tests
passed in 5.50 seconds (74,756 KiB maximum RSS). The independent synthetic
catalog evaluation passed 17/17 in 0.11 seconds (23,028 KiB); it does not
measure this new recommendation workflow. JavaScript and shell syntax checks
passed. These results do not replace a full or connected regression.

## Quantity clarification and reviewed selection increment

For an existing server-interpreted food continuation with a candidate context,
quantity clarification now provides an owner-bound challenge and accepts a
strict integer answer. The answer advances the persistent draft revision,
rotates the session context and rechecks the bounded candidates. Old answers
and old contexts cannot be reused. Results remain read-only unless all
unresolved details have been cleared and the request restrictions were already
reviewed and saved on the current order. This currently supports only quantity
answers; it is not a generalized answer-and-resume implementation.

For that bounded saved-restriction case, a verified card opens an explicit cart
review. Creation and application use the existing versioned proposal and MCP
`add_to_cart` proposal path. Applying the proposal rechecks the catalog/cart
fingerprint, meal revision, request ownership and revision within the same
SQLite write transaction that validates and changes the entire cart. It does
not approve checkout. Account restrictions and reviewed order restrictions
continue to govern subsequent previews and orders. This is not yet general
constrained discovery: unsaved restrictions, unanswered categories, other
clarifications, free-form chat grounding, cross-restart UI resumption, change
impact and reconciliation remain incomplete. Candidate contexts are still
session-bound and expire on replacement.

After this increment, a focused batch of 114 recommendation, request,
continuation, commerce, network-probe, Genie guard and mocked-provider tests
passed in 7.39 seconds with 76,864 KiB maximum RSS. The 17-case independent
catalog evaluation also passed; it is not an end-to-end acceptance. The
focused selection test directly exercises the real SQLite proposal and commerce
functions through fresh preview and explicit simulated placement, including
cross-account denial and duplicate approval. It does not exercise authenticated
HTTP, the MCP SDK, or a browser. Additional tests reject changed catalog and
request revisions before proposal application. No full regression or connected
or browser acceptance was executed for this increment.

## Bounded natural-language and order-review continuation

A conservative read-only grammar now accepts literal requests of the form
`find vegetarian <dish> [from <restaurant>] [without <supported allergen>]`
and the corresponding `jain` form. Supported exclusions in this grammar are
soy, milk/dairy, peanut and egg; arbitrary added qualifiers fail the grammar.
It searches through the existing authenticated MCP path, independently checks
the bounded results, and emits one compatible recommendations event. It does
not mutate the cart. This grammar is not a general natural-language parser and
does not cover explicit egg-class requests, cuisine, numeric spice, ETA,
servings or monetary limits in that same frame; other existing workflows retain
their separate support and limitations.

After portion confirmation, unsaved supported request restrictions can be
reviewed and explicitly applied to the current order through the existing
proposal/MCP transaction. The review does not change account settings or remove
cart items. An incompatible cart remains in place with checkout blocked; a
previous preview cannot authorize the changed cart. If the cart remains
consistent, the server searches again and issues fresh evidence. A verified
candidate can then be selected through the separately reviewed cart proposal.
The current browser interface exposes these controls; it has not been exercised
in real Chrome for this increment.

An authenticated owner can retrieve a non-expired persistent draft after a
session replacement. The UI keeps an owner-scoped opaque draft reference and
shows the recovered requirements as reference only. It does not restore the
original food/restaurant query, candidate references, pending approvals, or an
actionable recommendation: a fresh search is required. A full browser or server
restart workflow has not been accepted.

Two dedicated recommendation runners are prepared and syntax-checked; neither
has been executed. They cover a bounded natural-language discovery, portion
answer, order-restriction review, verified selection and approved simulated
checkout, and explicitly do not cover refinement, reconciliation or restart.
They are not the mandatory complete acceptance. See
[recommendation acceptance status](RECOMMENDATION_ACCEPTANCE_STATUS.md).

A focused batch of 122 tests passed in 8.30 seconds with 76,900 KiB maximum
RSS. The existing independent synthetic catalog evaluation passed 17/17 in
0.13 seconds with 22,784 KiB maximum RSS; it does not measure the new end-to-end
workflow. Full isolated regression, connected and browser acceptance remain
unexecuted. There is no frozen Phase A2 revision or Phase B readiness claim.

## Repair evidence and recovered search increment

Repair reviews now include independent checks of each previous selection,
preserved quantities and a separately labelled change against current listed
subtotal. Individual checks do not establish that shared whole-cart limits are
satisfied; the proposed entire cart is separately verified. Existing proposal
transactions still require explicit approval, reject changed state, and recheck
the complete cart. A focused test covers an incompatible Jain refinement,
preservation of one unaffected portion, stale checkout rejection and a reviewed
replacement. This is bounded to the existing repair planner's supported search;
it does not implement generalized typed conversational refinement.

Newly created drafts retain supported literal search terms. An authenticated
owner can explicitly run a fresh search from a recovered draft; the request ID
and revision remain bound while new candidate references are issued. Older
drafts without saved search details must be searched again manually. Old
contexts and approvals are never restored. The associated in-process test uses
mocked search transport; real restart and browser acceptance are still pending.

The dedicated connected and browser scripts have been extended with intended
refinement and reconciliation assertions. They remain unexecuted and must not
be treated as evidence. The bounded ranking evaluation compares three numeric
spice preferences on a three-item independent synthetic catalog subset: mean
absolute top-result distances were 1.0 for catalog order, approximately 0.67
for cheapest eligible, and 0.0 for preference ranking. This is a small fixture,
not a claim about broader outcomes or global optimality.

Latest supported validation after repair/recovery changes: 158 focused tests
passed in 8.11 seconds (78,196 KiB maximum RSS), including a simulated
independent-verifier UNKNOWN at both repair review and commit. The independent
catalog evaluation passed 17/17 in 0.05 seconds (22,912 KiB); the small ranking
comparison passed in 0.22 seconds (34,896 KiB). Neither evaluation is an
end-to-end connected or browser acceptance. JavaScript and runner syntax checks
passed. The isolated full suite and prepared connected/browser runners remain
unexecuted; no freeze is announced.

## Bounded candidate consolidation

The operator-facing bounded candidate procedure is in
[BOUNDED_CANDIDATE_ACCEPTANCE.md](BOUNDED_CANDIDATE_ACCEPTANCE.md). It defines
the supported contract and a fail-closed, sequential isolated acceptance run.
The connected runner has additional assertions for the requested restrictions,
cross-account selection denial, independently verified repair, persisted
quantities and duplicate repair approval. Its server restart is a real process
restart against the same synthetic database. The browser runner is separate
from the flagship runner. Neither has been executed in this environment.

The last focused batch passed 160 tests in 8.22 seconds (76,876 KiB maximum
RSS). A separate planning, policy, advanced meal, recovery and routing batch
passed 63 tests in 1.27 seconds (72,280 KiB). Browser lifecycle/request-monitor
unit tests passed 2/2 in 0.10 seconds (56,312 KiB). The current independent
catalog evaluation passed 17/17; the bounded three-preference spice comparison
and its limitations are documented above. Full isolated regression, connected
and Chrome results remain operator acceptance gates and have not run here.

## Experimental owner-bound search-draft refinement

The separate development revision permits explicit atomic add, replace and remove operations for six supported temporary search fields (diet, allergens, quantity, numeric minimum/maximum spice, ETA). It uses the existing persistent request and revision lock, composes current account and reviewed-order policy, rejects conflicting batches, and invalidates affected recommendation contexts. Recovered-request UI permits editing quantity, diet and exclusions before a fresh search. No cart, reviewed order requirement, checkout preview or order is changed by editing a search draft; consequential changes still require their existing explicit review. This is a bounded intermediate capability: budget, dish class, cuisine, scoped or locked edits, generalized graph propagation and checkout invalidation are not implemented here. Focused local tests do not establish real connected or browser acceptance.

The recommendation connected runner is extended with an owner-bound draft quantity change, cross-account denial, persisted revision check, stale-reference rejection, unchanged cart assertion and fresh discovery. This extended connected scenario is prepared but has not been executed; the corrective baseline's earlier connected pass does not validate this development revision. Browser interaction with the new controls is also unverified.

## Experimental reviewed-requirement impact

A subsequent development revision compares request requirements independent of storage order while preserving duplicate/value distinctions. Reviewed request-requirement proposals now include versioned, independently computed whole-cart and per-item impact, changed requirement values, current/proposed cart versions, and explicit unknown/invalid outcomes. The impact is recomputed in the transaction before application. The interface presents the bounded result and makes clear that replacements and locks have not been evaluated. Existing cart contents remain unchanged until approval; checkout still follows existing authority checks. This is not generalized reconciliation, complete graph propagation, independently verified receipts, or an optimality claim. The expanded connected scenario is prepared and not yet accepted.

The earlier development connected run failed at the cross-account assertion after application restart. Its second session was created before the restart; the response status was not recorded, so the exact cause remains unproven. The prepared runner now creates a fresh second session and reports unexpected status. Independent rerun is required.

## Experimental reviewed budget reconciliation

The development revision adds an explicitly requested budget-reconciliation review for whole-order and per-item limits. It reuses the current proposal and cart transaction path: a customer can review and approve a tighter budget even when the current cart would become incompatible. Approval preserves the cart and blocks checkout until separately reviewed repair; it does not automatically replace or remove items. Impact evidence is independently checked at review and rechecked during application. If independent verification is unknown or invalid while the ordinary snapshot claims checkout readiness, the review fails closed.

The existing bounded repair searches supplied candidates and independently verifies the resulting whole basket before review and application. Its ordinary-cart repair path now rejects active meal locks and fences concurrent meal-intent revisions; users must use meal repair for locked choices. This is not a generalized graph, does not establish all meal-slot reconciliation, and does not prove global optimality. The planner's ordinary-repair ordering is lexicographic: hard feasibility, minimal absolute quantity difference over the supplied candidate pool, recorded comparison facts, lower food subtotal, then stable item ordering. Unknown facts and truncated candidate coverage limit any proof. In one deliberately small two-slot synthetic fixture, independent enumeration found two feasible baskets: the selected basket preserved one original portion at 35500 paise; the cheapest cost 35000 paise and preserved none. This is not a broad performance claim.

The dedicated HTTP/MCP/SQLite budget acceptance runner is prepared but has not been executed. The original MCP tool set, explicit review and separate checkout approval remain unchanged. Browser interaction with the new budget control is not independently accepted.
