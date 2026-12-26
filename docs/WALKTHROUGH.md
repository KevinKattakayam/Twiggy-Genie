# Walkthrough

The earlier demonstration below is retained as historical guidance. The
implementation and acceptance update at the end records the current scope;
do not treat earlier browser or provider observations as current acceptance.

## Reproducible local synthetic walkthrough

Use a fresh temporary SQLite path and the README's loopback startup command
with `TWIGGY_PROVIDER=demo`. This provider is a scripted demonstration, not a
language model. The catalog, delivery point and orders are synthetic; no
payment or delivery occurs and fees and taxes are not modelled.

1. Start a Pune guest with a vegetarian profile and peanut exclusion. The
   optional sample delivery point is a synthetic location, not the user's
   address. Ask “show food,” inspect a returned dish and its match details,
   and point out that menu data cannot rule out cross-contact.
2. Add Jain dal rice, then use the cart control to make it two. Expand the
   results' basket planner: choose paneer rice bowl for one slot and Jain dal
   rice for the other, then select **Review repair using these choices**. Show
   the before/after and explicit **Replace cart** action; no order is placed by
   this action. This is a selected-choice review, not an actual disruption.
3. Select **Review order**, inspect the server preview and unmodelled fees,
   then explicitly approve the simulated order. Show the simulated status and
   cancel while cancellation remains available. For a separate >₹2,000
   synthetic cart, the UI requires a second approval.
4. Explain interrupted-response recovery using the tested browser procedure:
   when a cart-edit response is deliberately dropped, **Check current cart**
   fences the earlier versioned edit. The result does not prove which request
   caused the observed state. Placement recovery is a different read-only
   lookup and must not be treated as proof that an absent order failed.
5. One observed failure: an operator reported an earlier live Groq quantity
   turn whose cart stayed at one with no recorded tool outcome. The assistant
   text was not captured, so its cause is unknown. Genie was changed to supply
   a minimal current MCP cart context and avoid claiming unconfirmed edits;
   a later operator-reported Groq run changed the quantity to two. The later
   trace also had rejections whose causes were not recorded. These are
   synthetic, operator-reported observations, not official evaluation.

The exact scripted prompts above are a bounded demonstration. They do not
prove general natural-language coverage or a real-provider result. A catalog
disruption can be exercised only in an isolated test database with the
documented browser smoke; it is not a production restaurant control.

### Reproduce the disruption rehearsal locally

This automated rehearsal changes dish availability and price directly in a
**disposable synthetic SQLite database**, creates test accounts and simulated
orders, and restores the fixture values afterward. Never point it at a shared,
staging, organizer or existing user database. It is not a merchant feature.
Screenshots may contain test-account information; review them before sharing.
With Node 22, Chrome and the dependencies installed, start from the project root:

```sh
workdir=$(mktemp -d /tmp/twiggy-demo-XXXXXX)
printf 'Temporary rehearsal directory: %s\n' "$workdir"
export TWIGGY_DEV_DB="$workdir/demo.sqlite3"
export TWIGGY_MCP_URL=http://127.0.0.1:8767/mcp TWIGGY_PROVIDER=demo
python -m tools.migrate
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8767 --workers 1 --no-access-log
```

In a second shell, set `workdir` to the printed temporary directory and
`TWIGGY_BROWSER_PYTHON` to the absolute path of that environment's Python:

```sh
TWIGGY_BROWSER_DISRUPTION=1 TWIGGY_BROWSER_PYTHON=/absolute/path/to/python \
  TWIGGY_DEV_DB="$workdir/demo.sqlite3" \
  node tools/browser_smoke.mjs http://127.0.0.1:8767 "$workdir"
```

The smoke exercises a reviewed replacement after marking synthetic paneer rice
unavailable, and separately a price-change repair; it also captures desktop and
mobile screenshots. Stop the local server when finished. This automated test
does not demonstrate an external deployment or a real provider.

1. Open Genie with a synthetic Pune catalog. Sign up, choose a diet and
   restricted allergens, and set a budget. Show that the profile persists
   across sign-out and sign-in.
2. Ask the labelled demo to show food. Expand the match explanation. The
   menu fields explain eligibility and leave kitchen cross-contact uncertain.
   “Make it two” updates an unambiguous cart. Try a named swap and inspect
   the original cart after a rejected replacement.
3. Show that the browser goes through the same authenticated MCP tools as an
   official SDK client. Use the README client example with a separate eval
   identity and show that its cart is isolated.
4. Review the actual preview and show expiry. The application owns placement
   authority. A confirmation binds the reviewed server state. Human approval
   in an external host remains that host's responsibility. For more than
   ₹2,000, show Genie asking for a second approval.
5. Show automatic simulated status refresh while an order is displayed, then cancel an eligible order. Explain that an interrupted placement
   is investigated with a read-only lookup. The same browser can recover for
   24 hours. A missing result may still be pending.
6. Report the acceptance evidence and limitations precisely. Developer Chrome
   exercises the deterministic script and synthetic data. An operator reported limited live Groq scenarios with synthetic data.
   PostgreSQL, official intent evaluations and external HTTPS remain separate
   acceptance gates. Use a real failed organizer run in this segment only
   after that run and its fix exist.

## Evidence for the demo

- **When Genie asks or acts.** An ambiguous quantity request gets one
  question. A specified replacement is looked up through MCP and attempted
  atomically. A model edit carries the cart version read by the agent so
  a concurrent edit rejects the request instead of overwriting newer constraints.
- **When a checkout response disappears.** The mobile browser smoke interrupts
  a successful HTTP response and checks the existing order. The app issues
  no automatic replacement order. The recovery capability has a 24-hour
  window. A cookie that outlives the eight-hour authorization window can
  still support read-only recovery.
- **Observed synthetic evaluation failure and fix.** The first Genie evaluation
  stopped because the judge intersected a set with a dictionary. It now
  compares dish ID keys explicitly. The rerun completed all six synthetic
  scenarios. This was a judging-code error during a development run. An
  official failure and rerun await the supplied organizer intents.

Signing in again retires the earlier session and its MCP credential. The
recovery cookie can outlive authorization to support read-only lookup. The
latest synthetic runs used the deterministic provider and local MCP; they are
not the organizer's official intents.

The staging probe checks discovery and isolation using two fresh evaluation
identities and the official MCP SDK. Its result is independent of the
synthetic Genie evaluation, and external HTTPS acceptance still requires an
authorized staging deployment.

If catalog data changes after items enter the cart, checkout may require
review. Genie can show which saved items are left without quoting an
invalid total. Remove or reduce affected items, then get a fresh preview.
The extended synthetic Genie run separately checks declined preview,
stale review and dietary conflict. The first post-change run exposed a
stale metadata-parser reference in Genie search. After correction, all
nine scenarios passed.


---

# Twiggy Genie: implementation walkthrough

This is a guide to the current implementation and its limits, not a claim of
production readiness. The system uses a simulated commerce service: it does
not charge a payment method or dispatch a real delivery. Explain any design
decision in your own words and inspect the linked code before the walkthrough.

## Customer journey and trust boundaries

1. The browser in `frontend/` talks to FastAPI routes in `backend/genie.py`.
   Account and session handling bind requests to an owner; application routes
   use an authenticated official MCP client to reach the commerce tools.
2. A provider can interpret a request, but server code validates its arguments
   and authoritative catalog facts. The scripted `demo` provider is a bounded
   development script, not a language model.
3. A recommendation or comparison is informational. Reviewed proposals bind
   the proposed change to current state, and the customer approves the change.
   Checkout has a separate preview and approval; a model cannot approve it.
4. Prices are food subtotals. Fees, tax, live inventory, real payment and real
   delivery are not established by the simulator. Allergen labels cannot rule
   out cross-contact; unknown allergen facts cannot prove an exclusion safe.

## Catalog and change evidence

The generic catalog adapter validates canonical facts and records provenance.
The organizer adapter is an import path, not a second source of truth. For the
organizer diagnostic, the explicit `listed` simulator policy treats listings
as available because the supplied data lacks an availability field; it is not
live-stock evidence. Do not publish the restricted source archive or private
evaluation databases.

`backend/catalog_revision.py` maintains a catalog generation and monotonic
revision with SQLite transaction boundaries. Entity-change details support
selective recomputation when history is complete. A change and reversal can
restore identical content but cannot restore the old revision identity.
Missing or incomplete history requires conservative recomputation. Configured
history retention is not a claim of unlimited historical reconstruction.

## Intent Assurance Graph and discovery

`backend/intent_graph.py` represents supported dependencies and affected nodes;
`backend/recommendation_recomputation.py` uses the graph and revision evidence
to decide which candidate feasibility checks can be reused. The city path
rediscovers its declared pool and rebuilds ranking, so a newly eligible dish
can change the result. The selective path is bounded: pools outside its
supported scope use full recomputation within configured discovery admission.
Informational reuse does not preserve customer authorization. Previous
synthetic measurements showed selective execution slower in the measured
workloads; avoided evaluations are not proof of lower end-to-end latency.

## Requirements, allocation and repair

`backend/request_intelligence.py` composes typed, scoped requirements;
account and reviewed order restrictions remain authoritative. `backend/meal_intent.py`
stores meal-slot revisions and locks. `backend/planning.py` performs bounded
candidate search, and the allocation verifier checks proposed assignments.
Explain the actual search scope and whether it completed: a bounded or
unknown result is not a proof of global optimality or infeasibility.

Repair compares a disrupted assignment with alternatives, preserving valid
choices and locked selections where supported. A review precedes application.
`backend/conflict_diagnosis.py` provides bounded conflict evidence; a
subset-minimal explanation is not automatically a minimum-cardinality proof.
Scenario comparisons use explicit hypothetical disruptions rather than
invented probabilities and distinguish verified, unknown and incomplete
results.

Qualitative spice does not imply a number. After a supported combined request
is reviewed, the customer can provide a 1–5 bound, review that change, and
resume the original search. Missing or zero spice data does not satisfy a
numeric bound. The continuation is state-bound and does not add an item.

## Evidence, transactions and recovery

`backend/decision_receipt.py` stores owner-scoped historical decision evidence
and supports independent checking within its declared scope. A digest is not
a digital signature; issuer authenticity and managed signing keys remain open.
Historical receipts are not current approval.

Catalog revision, cart version, intent state, owner/session and expiry checks
protect reviewed proposals and checkout. `backend/cart_lifecycle.py` tracks
supported operation identities; unknown outcomes must not be blindly replayed.
`backend/cart_outbox.py` and the existing recovery paths support bounded local
reconciliation. A known committed retry differs from a new mutation.
`backend/recovery_admission.py` provides opt-in safeguards for supported paths;
the synthetic rollback-cancellation pilot is not complete disaster recovery.
Restoring an older database can lose committed operation evidence. Independent
durable recovery evidence, general reconciliation and production restoration
remain enterprise work.

## Provider orchestration

`backend/groq.py` and `backend/provider_orchestration.py` implement the
configured provider and bounded orchestration mechanisms. Timeouts, failure
classification and mutation uncertainty affect whether continuation is safe.
Do not claim every provider, budget or post-restart continuation path is fully
accepted. Provider credentials belong in an operator-controlled secret source,
never the repository, evidence report or browser.

## Evidence to discuss

- A prior local integration run passed 594 backend tests, 20 discovery and
  11 conversation cases, eight single-candidate comparisons and seven
  synthetic connected flagship checks. The full run used source manifest
  `179705f3f4a7843ca251eb589638b149291c3587fdf88d2c7e020e8ee14af39c`;
  subsequent changes include stronger focused tests, documentation and an
  unexecuted operator evaluation wrapper.
- A separate operator-run live flagship on earlier manifest
  `04027a47c17052fcea68e755862c17c431398be05812659008b5e7fbd8dac6ed`
  reported eight checks passed. The model interpreted the initial intent;
  allocation and repair followed deterministic workflow routing. The provider
  response did not report the model identity or billing data.
- The scripted 40-intent organizer diagnostic recorded 22 successes and 18
  indeterminate outcomes. Only five cases had observable constraint checks.
  This is not a live-model score or evidence of a 95% task success rate.
- Browser acceptance, a broad live evaluation, reviewed current-source
  publication, persistent HTTPS, external MCP acceptance and account-specific
  submission remain open. Source-only secret scanning is not a security audit.

The canonical `FEATURE_PRESERVATION_27.md` register retains the unfinished
Phase A–M and research gates, including the unavailable final red-team source.

## Twenty-minute source-grounded walkthrough

1. **Minutes 0–3: request to checkout.** Trace the authenticated browser request through `frontend/app.js`, `backend/dev_api.py` and `backend/genie.py`; identify the customer session, typed draft, grounded results, reviewed selection, cart and separate checkout approval. Model output proposes actions; authoritative checks and explicit customer review govern mutations.
2. **Minutes 3–5: interoperability.** Show the official MCP service and its eight tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`. Describe local SDK evidence separately from the unexecuted external deployment acceptance.
3. **Minutes 5–8: intent and discovery.** Follow `request_intelligence.apply_draft_edits` and `genie.search_continuation`: saved account restrictions remain authoritative, numeric minimum and maximum apply before the candidate cap, and unknown spice is not a match. Qualitative spice is not converted to an invented number. Explain `recommendation_recomputation.py` and the bounded informational graph; larger or unsupported scopes require full recomputation. Reused information is not authorization.
4. **Minutes 8–11: meal decisions.** Inspect `planning.plan_basket`, `_HybridSearch`, `allocation_verifier.py`, `planning.repair_comparisons`, and `conflict_diagnosis.diagnose_slot_budgets`. Explain bounded search and independently checked assignments, locks, scoped requirements, and the distinction between unknown, bounded search and proven infeasibility. Do not claim global optimality for a truncated search.
5. **Minutes 11–14: review and safety.** Follow `proposals.py`, `commerce.py` and `decision_receipt.verify`: catalog generation/revision, intent and cart state, owner, expiry and explicit approval have separate roles. Explain idempotent committed retries and unknown-outcome fencing. A receipt digest is integrity evidence, not a digital signature or independent key-managed authenticity.
6. **Minutes 14–17: durability and deployment.** Show SQLite transaction and outbox boundaries, `recovery_admission.connect`/`require_admitted`, and why recovery epoch fencing does not prove independent disaster recovery. Explain persistent storage, TLS, provider secrets and the host prerequisites in `DEPLOYMENT.md`. The synthetic rollback-cancellation pilot is not general restoration.
7. **Minutes 17–20: evidence and limitations.** Explain the source-bound independent synthetic multi-turn cases, previous live flagship, the scripted organizer diagnostic's indeterminate outcomes, and current browser, live organizer, release review, external MCP and deployment gaps. Contrast deterministic routing with model inference and describe the concrete next acceptance needed for each.

### Questions to practice

- **Why can an old recommendation not authorize a new purchase?** Informational evidence is separate from the owner-scoped reviewed proposal and transaction-bound checks; authoritative revisions and cart/intent state can invalidate a previously reviewed action.
- **Why filter spice both before and after MCP discovery?** Pre-filtering prevents the bounded result pool from omitting a later eligible dish; local checking guards against incomplete upstream facts. Unknown numeric spice is not treated as satisfying a bound.
- **What does nonvegetarian mean in the search editor?** It permits unrestricted diet; it does not require a meat dish or override a vegetarian account restriction.
- **How does a customer correct a search without ordering?** The draft editor and resume path update/search a request only. A consequential requirement change and a selection each have their existing explicit review and approval steps.
- **When is an optimization result globally optimal?** Only when the declared search and verification establish completeness for the stated candidate space; bounded runs must report their actual limitation.
- **What happens after an uncertain mutation?** The lifecycle must retain uncertainty and avoid blind replay; known committed operations can be recovered through the supported idempotency path. The existing pilots do not prove full disaster recovery.
- **Is a receipt a signature?** No. The existing canonical digest supports checking integrity; signing keys and authenticity are separate unfinished work.
- **How strong is the live evaluation?** State the actual source and cases: the earlier eight-check flagship used a model for initial interpretation and deterministic allocation/repair; it is not current-source organizer or external production acceptance.

A subsequent release-acceptance source, manifest `42127aa201d9185c64b5de86aed890f4adcf0c02178480c61782e90c297a7eea`, passed 601 backend tests, 20/20 discovery, 11/11 conversation, 8/8 single-candidate comparison and 7/7 connected scripted flagship checks. This evidence predates the organizer-interruption changes and is not live or browser acceptance.

The allocation review's **Check decision evidence** control now exposes the
owner-scoped reference. The **Retrieve decision evidence** form calls the
existing authenticated `genie.recover_allocation_receipt` route; the backend
recomputes verification against captured facts and labels whether the current
state differs. Its unsigned digest is not a signature, and neither creating nor
retrieving the receipt authorizes a cart mutation or order. The connected
synthetic test checks current and stale readings, another owner's rejection,
and unchanged cart items and order state. Actual browser, cross-restart and
independently managed authenticity acceptance remain open.

Allocation and repair reviews also expose explicit hypothetical dish loss,
price-increase and restaurant-closure choices. `frontend/app.js` submits the
selected scenario to `genie.inspect_repairability`, which uses
`proactive_repair.evaluate`; it does not mutate catalog or cart state. Results
are bounded by the supplied candidate pool and do not imply scenario
probabilities. A connected synthetic check observed three distinct outcomes;
actual browser acceptance remains open. Recovered unsigned receipt JSON can
be inspected with a warning that it contains decision requirements and menu
facts; its digest is not a signature and conveys no approval.

The comparison panel now lets the customer specify one to three common
hypothetical dish, price or restaurant changes for up to three verified
choices. `proactive_repair.evaluate` rejects identical repeated scenarios;
`proactive_repair.compare` reports within-set cost/verified-coverage trade-offs
only for comparable applicability and determinate evidence. A connected
synthetic case independently specifies food subtotals and expected outcomes
for two baskets across three scenarios, checks duplicate rejection, and checks
that no cart, catalog or order mutation occurred. These are bounded
hypotheticals, not predictions, global optimality or authorization. Browser
and live-model interaction remain unverified.

An optional observed provider-token threshold is configured through
`TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT`. `workflow_context.Workflow` sums
provider-reported input and output usage and blocks subsequent model tool
dispatch if the threshold is reached or usage is missing. A failed call can
have unreported consumption; with this option configured, automatic fallback
after such a failure is suppressed unless the primary circuit was already
open before dispatch. This is a process-local, post-response admission check,
not a hard billing cap or durable workflow journal. A synthetic connected
HTTP/MCP test exercised the limit, missing usage, a committed cart update and
restart; it did not perform live provider inference.

For a previously interrupted version-bound cart addition, the customer can
now discover their own pending operation through `genie.pending_cart_operations`
and explicitly invoke the existing transactional reconciliation. A synthetic
HTTP/MCP test injected failure before dispatch and response loss after commit,
then restarted the application: noncommit was fenced in the first case and a
single committed operation and outbox event were preserved in the second. The
journal is inside the primary SQLite database; it is not independent evidence
for disaster recovery and does not persist or resume a provider workflow.

Optional pre-dispatch admission estimates serialized provider-request size as
UTF-8 bytes divided by a configured heuristic and reserves a configured output
allowance. Provider requests receive a supported per-response output maximum.
The estimate is not a tokenizer guarantee or a hard billing cap, and its
process-local budget is not a shared cross-process quota or durable workflow
state. An authenticated synthetic HTTP/MCP check observed zero provider calls
and no cart or order mutation when the estimate could not be admitted.

Provider attempts now have a separate, primary-database journal. The application
records `DISPATCH_POSSIBLE` in a committed SQLite transaction before invoking a
provider adapter. Receipt of a response and reported usage are distinct
compare-and-set transitions. With a configured estimate limit, missing or
unresolved usage prevents further reservations for that workflow. A process
may die immediately before or after dispatch, so the persisted reservation is
not proof that a provider received the request. The journal stores no request
or response text. It does not yet persist conversation state, permit safe
restart continuation, survive primary database loss, or set a hard billing cap.

`GET /api/genie/provider-workflows` provides owner-scoped, read-only inspection
of recent provider-attempt states after sign-in. It intentionally does not
resume work or authorize another provider call. A workflow left `ACTIVE` after
process loss should not be interpreted as proof that a worker is still running.
