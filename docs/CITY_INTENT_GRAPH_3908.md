# Revision .39.08 bounded city assurance

`POST /api/genie/recommendations/city-recompute` is an authenticated,
owner/session-bound informational product endpoint. Its declared discovery
universe is every catalog dish at restaurants with a known city matching the
owner's city, including closed and unavailable listings so their rejection is
visible. It rejects missing city/identity facts, duplicate restaurant or dish
identities, non-empty carts, and missing revision evidence. Pools above 20
listings use full recomputation rather than selective graph reuse. Admission is
bounded by `TWIGGY_CITY_DISCOVERY_MAX_CANDIDATES` (default 5000, configurable
from 20 to 50000); larger pools are rejected rather than reported as complete.
City comparisons run in a worker thread with a per-process limit of two; this
is not a cross-process or distributed capacity guarantee.
It does not represent a named-food search, complete catalog search across other
cities, draft, allocation or scoped meal request. Larger existing search
features remain available through their existing paths. An explicit conversational
city-comparison request invokes the same informational path only when there is
no active recommendation context, pending review, or meal plan.

Supported ephemeral inputs are quantity, additional food budget, dietary and
allergen requirements, numeric spice and maximum ETA. The effective budget
cannot exceed the current saved/profile budget; saved restrictions remain in
force. `allocation_verifier.verify` supplies statuses and reasons, while
`commerce.snapshot` checks the prospective cart. Unknown availability is not
accepted. Ranking includes only VERIFIED candidates, ordered by food subtotal
then stable candidate ID, as in the existing lowest-subtotal policy. Unknown and
invalid candidates remain visible but are not ranked. No result authorizes a
cart addition, review, checkout or expired context.

`intent_graph.city_recommendation_graph` extends the existing graph module with
source, discovery, candidate, ranking and result nodes. The product endpoint
always rediscovers the city pool. `city_recommendations` validates the prior
graph and complete catalog change interval, propagates changed facts through
the graph, checks candidate-specific projections, and recomputes impacted
feasibility decisions. It rebuilds ranking on every call. Newly added dishes
are freshly verified; removed dishes are omitted. Shared requirements change
all candidate decisions. Incomplete history, malformed graph, generation
change and missing evidence cause full candidate recomputation. Duplicate
identities and unsupported scope are rejected. Each VERIFIED candidate receives
another final production verification; this cost is included in the benchmark.
The full reference bypasses selective traversal but shares the production domain
verifier. A consistent SQLite transaction supplies the facts and revision; the
result is informational as of that snapshot, not a continuing authorization.

`catalog_revision.configure_history_retention` optionally bounds catalog-wide
revision rows per current generation and discards prior-generation ledger/detail
rows on future inserts; `compact_revision_history` performs explicit compaction.
The oldest retained revision and entity-evidence floors are durable; old
intervals fall back. The default remains unbounded until an operator configures
a limit. Detail records are bounded separately per revision. No secondary
archive is created; captured historical receipt content is not deleted. This is
not proof of privileged database integrity or a complete enterprise retention
policy.

`evals.city_graph_3908` measures service calls including state load, revision,
history, graph, full city rediscovery, candidate work, ranking and final
verification. Setup and mutation, HTTP and client transport are excluded. It
uses seven measured trials after two warmups with fixed seeds and pool sizes
5, 10 and 20, the selective-scope cap at the time of measurement. Its synthetic timings must not be extrapolated
to production or described as independent domain verification. Two independently
specified synthetic catalogs in `test_city_domain_oracle_3908` use the generic
canonical adapter; they are bounded fixture evidence, not externally independent
or live-model evaluation.

## Reviewed city selection

For an empty cart, no active meal plan, and a comparison with no additional
unreviewed diet, allergen, budget, spice or ETA restriction, a verified city
result carries a short-lived, owner/session-bound selection reference for the
first 20 ranked listings. This reference grants no cart or checkout authority.
Selecting a listing rechecks the captured catalog/recovery fingerprint, cart
version, intent revision and request revision, then creates a fresh existing
recommendation context. The existing `recommendations/selection/review` and
`proposals/apply` workflow performs a separate authoritative verification and
requires explicit approval. Ordering remains a separate confirmation.

An additional comparison-only budget or other restriction does not create a
selection reference: the customer must first review the applicable order
requirements through the normal workflow. A lost context-creation response can
be retried for the same candidate. A catalog change and reversal invalidates
the old reference or proposal; a finished city review can be replaced with a
new comparison. These claims are limited to the supported city scope, not
allocation-level or multi-slot selection.
