# Revision .39.03 intermediate scope

> Historical revision .39.03 snapshot: later graph, recovery-epoch and connected work is described in FEATURE_PRESERVATION_27.md and RECOVERY_ADMISSION_3905.md. Do not interpret this document as the current implementation status.

## Entity evidence

`catalog_revision.setup` installs a history-insert trigger that labels new
catalog-wide history entries incomplete. Existing histories do not gain invented
entity evidence during migration. The caller-owned transaction API
`catalog_revision.replace_catalog` compares unambiguous JSON objects, writes the
canonical catalog row, and atomically writes at most 1,024 entity/field changes
for the resulting revision. Object key ordering is ignored; array ordering and
typed values are significant. Serialization-only rewrites retain the existing
catalog-wide revision policy but have a complete empty change set. Identity
additions/removals and ordering changes are explicit. The evidence stores names
of changed entities and fields, not prior values or full catalog copies.

Direct SQL updates are still supported by the existing row trigger but produce
incomplete evidence. Duplicate identities, malformed old JSON, oversized change
sets, missing markers/details and generation replacement do not establish a
complete change interval. `changes_between` returns `None` in those cases.
The detail limit bounds one revision, not total retention: safe archival and
bounded total history remain open. No privileged database-writer integrity is
claimed. The helper does not provide an administrative HTTP endpoint.

## Read-only candidate reuse

`recommendation_recomputation._multi_evidence` admits only multiple already
verified candidates from one owner/session, an empty cart and no request draft
or extra typed requirements. It validates the existing recommendation graph,
all candidate identities, full candidate and restaurant projections, common
account/cart/intent inputs, and the current revision. `_multi_reusable` reads
complete interval evidence and uses `intent_graph.recommendation_affected` to
propagate changed fact nodes to candidate decisions. Only unaffected candidates
with matching dependencies may reuse cached feasibility; affected candidates are
recomputed. The result never authorizes selection, approval or checkout.
Additions, removals and ordering changes force full candidate recomputation.
Discovery, ranking, allocation, scoped requirements, candidate-pool completeness,
final ranking verification and general transitive graph acceptance remain open.
The full reference bypasses reuse but shares the production domain verifier.

## Renewed review

`genie.eligible_workflow` can route an explicit repair request when a stale
allocation is independently verified and no chosen item is currently unavailable.
The route requires preservation of every existing assignment and presents a new
proposal for explicit approval. The existing test runs the actual Genie route
with a synthetic mocked provider/MCP, not connected HTTP/MCP. Broad language
coverage and actual connected reversal acceptance remain unverified.

## Recovery boundary and other gaps

No trusted restoration epoch has been implemented. Restoring an entire database
can restore its own revision and authorizations; operators must not treat a
restored database as safe for new actions until an independently trusted recovery
procedure exists. The bounded fixture oracle covers ten simple one-dish cases;
it is independently coded but neither externally independent nor a ranking or
allocation oracle. No end-to-end performance superiority is established.
