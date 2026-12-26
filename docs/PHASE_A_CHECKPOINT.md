# Phase A baseline gate and implementation specification

## Phase A1 regression recovery

The operator's 358-test Phase A1 run failed two assertions and its source
manifests differed. The event wrapper had replaced the existing
`recommendations` event with `grounded_recommendations`, hiding results from
the existing evaluator and omitting the established `eligibility_checks`.
The recovery projects only independently verified candidate records into one
compatible `recommendations` event. It carries the structured evidence and
truthful unknowns, includes the candidate context on each selectable card, and
does not emit both events for the same results. The Groq proposal event is
likewise projected at the public chat boundary. Legacy free-form paths retain
their previously documented limitations.

The before/after manifests show changes to `backend/recommendation_assurance.py`,
`backend/tests/test_recommendation_assurance.py`, and `frontend/app.js`. The
assistant's Phase A2 editing overlapped that operator regression; the run did
not execute against one stable source. Its results remain historical evidence,
not an acceptance of the resulting source. Existing Phase A2 edits are
preserved but further Phase A2 development is paused. A fresh full laptop
regression with matching fingerprints is required before acceptance.

Status: **initial implementation; full current-revision acceptance pending**.
The operator reported 345/345 on the protected pre-change source, plus connected
and desktop/mobile acceptance. Its private snapshot SHA-256 is
`aa9ed5d194273831c32b21189ac9ed00390c5f051839219974e70b28d600139b`;
107 captured production, frontend, evaluator and tool files matched before
implementation. This is a baseline, not acceptance of the new revision.

The implementation has a five-minute, one-context-per-session candidate set;
the typed model proposal is limited to IDs, quantity and supported ranking and
kind. It reloads catalog, profile, reviewed cart settings, intent revision and
cart fingerprint, calls the existing independent allocation verifier and cart
policy, and rejects stale or foreign references. Current facts are rendered by
the server and the existing UI. Selection through a grounded card rechecks the
context and uses the existing versioned cart mutation and recovery path.
Contexts are lost on restart; search coverage is unknown or truncated, never
asserted complete. Digests are state fingerprints, not signatures.

This is not a complete Phase A subsystem. Only a narrow plain browse without
new request constraints can create selectable grounded cards. The reviewed
budget continuation can bind its existing typed request to a read-only context
and independently check temporary diet, allergens, quantity, numeric spice and
ETA against the prospective cart. Those candidates remain conditional because
the existing request type does not preserve whether quantity was explicitly
stated; meal categories can also be unknown. The existing approved budget review
may already apply restrictions to the order; issuing recommendation evidence
does not itself change account or order settings. Other model proposals are read-only
and do not establish unsaved natural-language constraints. Legacy recommendation
and free-form text paths remain outside the contract. Ranking supports catalog
order, known subtotal, numeric spice proximity and estimated whole-cart ETA. Generalized
clarification, full multi-turn language interpretation and current browser,
connected and live acceptance remain outstanding. The final sandbox full-suite
attempt ran 280 tests in 7.560 seconds with five loopback permission setup
errors, not a passing suite (8.24 seconds elapsed, 87,628 KiB maximum RSS). A
sequential focused batch passed 111 tests in 27.476 seconds (28.32 seconds
elapsed, 81,636 KiB maximum RSS), and the independent deterministic evaluator
passed 17/17. No live provider or historical organizer case was run.

The Phase A2 request did not provide a newer full-regression result and source
fingerprint: the operator's 345-test result predates Phase A changes. Pre-A2
code hashes match the preceding checkpoint's recorded hashes. The temporary
checkpoint under `/tmp` is not a durable backup. Full current-revision laptop,
connected recommendation and recommendation-specific browser acceptance remain
pending. The existing flagship runner does not prove the new workflow.

On the laptop, run from the project directory:

```sh
cd "$TWIGGY_PROJECT_DIR"
/usr/bin/time -f 'elapsed_seconds=%e max_rss_kb=%M' \
  /tmp/twiggy-env/bin/python -m unittest discover -s backend/tests -q
```

Run the current suite on the laptop before accepting the revision. Keep
the prior release and evidence recoverable and record the exact source
fingerprint, environment and test output. The workspace has no usable Git
checkout. A temporary local snapshot is not a durable backup and has not been
cleared for publication.

## Confirmed boundary and dependencies

The existing `search_restaurants` and `get_menu` MCP paths retrieve catalog
facts and apply existing account/order safety policy. Genie adds filtering and
emits structured `recommendations` events consumed by the existing frontend.
The model can also emit free-form text; its claims are not universally bound to
the structured candidates. A search is not an approval or a cart mutation.
The pre-existing `SEARCH_CONTEXT` and `search_intent` support limited
continuation; the new owner-bound references have the narrower scope above.
Catalog availability may be simulated; absent allergens, ETA or spice must not
be labeled verified. The parenthesized-variant and cuisine/allergen corrections
and current evaluation semantics are protected.

## Original bounded contract and outstanding work

1. **Issue context.** After an authorized search, bind a bounded set of actual
   returned candidate references to the authenticated owner and session, search
   scope, creation/expiry, profile and order constraints, cart/intent revisions,
   catalog fingerprint, and known search truncation/completeness. A random
   handle is a lookup key, not authority. Prefer a short-lived session-scoped
   lifecycle with bounded storage if it meets cross-process and restart needs;
   absent proof, fail closed after restart and require a fresh search. Preserve
   the eight existing MCP tool schemas.
2. **Validate model proposals.** A strict typed bounded proposal may contain
   only a context reference, candidate references from that context, quantity,
   and explicitly supported preference fields. Reject extra fields, invented
   candidate IDs, invalid quantities and context/session/owner mismatches.
   Model-supplied price, allergens, ingredient facts and checkout claims carry
   no authority. Preference ranking is separate from eligibility.
3. **Reverify.** Independently reload current catalog, user, order and intent
   state; reject stale or substituted identities. Recompute open/availability,
   diet and reviewed request restrictions, known allergen data, quantity,
   item/whole-order budget, numeric spice and requested ETA. Distinguish
   verified, rejected, unknown, stale and ambiguous. Do not infer missing facts,
   cross-contact safety, a global no-match or unmodeled fees. Revalidate again
   at any cart mutation and retain existing transaction/approval fences.
4. **Render.** Produce a versioned `recommendation_evidence_v1` envelope with
   canonical candidate and restaurant IDs, verified facts and constraint
   outcomes, unknowns, quantity/subtotal, relevant versions, search scope and
   coverage, explicit ranking reasons, and required approval. No digest is a
   signature and no tamper-proof claim follows. Display factual cards from
   server-owned fields. Keep any model explanation visibly non-authoritative;
   supported grounded responses must not leak unverified item claims through
   surrounding prose. Unrelated free-form paths remain explicitly outside any
   universal-grounding claim until separately designed and tested.
5. **Continue.** Deterministic ranking starts with known explicit preferences,
   transparent weights, and stable tie-breaks; unknowns are never favorable.
   Ask only when uncertainty changes eligibility, quantity, budget scope,
   identity, authorization or a proposed mutation. Browsing remains read-only.
   Selection triggers fresh verification, followed by existing explicit cart,
   preview, checkout and high-value approval controls. Never replay a mutation
   on provider timeout or unknown outcome.

Lifecycle choices, race behavior and compatibility are design decisions to
validate, not facts about the current implementation. Avoid adding a durable
schema migration or provider abstraction unless acceptance demonstrates a
need. The later provider-fallback, optimization and signed-receipt phases are
outside this checkpoint.

## Independent acceptance gates

Use an independently authored synthetic catalog and separately written oracle.
Exercise vegetarian/Jain/egg requirements; exact and variant allergen
conflicts; compatible similar names; mixed/unknown/contradictory records; missing
items or restaurants; quantity and budget boundaries; unknown spice and ETA;
stale context; profile, catalog price/availability and cart changes;
cross-account and fabricated references; hallucinated model prices and merchant
injections. Confirm zero mutation for browsing, explicit multi-turn selection,
budget tightening and new restrictions, timeouts before and after mutation,
checkout approval and duplicate placement protection. Include deterministic
ranking versus an independent simple baseline. Report eligibility correctness,
relevance, clarification, completion and state integrity separately.

Run focused suites sequentially, the full backend suite, independent
deterministic evaluation, and current connected HTTP/MCP and desktop/mobile
browser acceptance. Live inference is separately operator-authorized and quota
confirmed. Preserve historical organizer results and keep first-turn and
multi-turn outcomes separate. Do not publish private organizer files, evidence,
credentials, local snapshots or the research files outside the project.

Research source and extension decisions are in
[enterprise roadmap](ENTERPRISE_ROADMAP.md) and
[traceability](RESEARCH_TRACEABILITY.md). The separately identified final
competitive red-team report remains unlocated; its content is not inferred.

For these examples, set `TWIGGY_PROJECT_DIR` to the reviewed local source directory. Historical results are not current deployment acceptance.
