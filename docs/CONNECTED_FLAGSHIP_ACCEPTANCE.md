# Connected flagship acceptance (synthetic data)

Set `TWIGGY_PROJECT_DIR` to the project directory and `TWIGGY_PYTHON` to the
Python executable in the installed environment before running these commands.
These are mock-model tests: no Groq account,
network request to Groq, organizer archive, or real order is involved. Each
runner needs a fresh independent catalog and makes simulated orders. Do not
point the synthetic browser procedure at another database or an ordinary
server. The mock provider uses scripted synthetic responses and is not a test
of language generalization; explicit workflow actions may bypass the stub.

The first command imports a fresh disposable database, starts the actual server,
runs real HTTP and official MCP SDK Streamable HTTP checks, writes `result.json`
and stops the server. The output directory must not already exist:

```sh
cd "$TWIGGY_PROJECT_DIR"
umask 077
"$TWIGGY_PYTHON" -m tools.connected_flagship_acceptance \
  --output /tmp/twiggy-connected-acceptance-NEW --port 18883
```

For browser rehearsal use a **different**, new private directory. Start this
server in a terminal and keep it running while the browser runner runs in a
second terminal. Stop it with Ctrl-C afterward. The server starts only when
its database has the independent source and no existing users. The model stub
is process-local; there is no response-injection endpoint.

```sh
cd "$TWIGGY_PROJECT_DIR"
umask 077
BROWSER_DIR=/tmp/twiggy-browser-acceptance-NEW
mkdir -m 700 "$BROWSER_DIR"
"$TWIGGY_PYTHON" -m tools.import_catalog --format json \
  --mapping data/fixtures/independent_catalog/mapping.json \
  --restaurants data/fixtures/independent_catalog/restaurants.json \
  --dishes data/fixtures/independent_catalog/dishes.json \
  --source independent-synthetic-v1 --availability strict \
  --audit "$BROWSER_DIR/import-audit.json" --database "$BROWSER_DIR/catalog.sqlite3"
"$TWIGGY_PYTHON" -m tools.connected_flagship_acceptance --serve \
  --output "$BROWSER_DIR" --database "$BROWSER_DIR/catalog.sqlite3" --port 18884
```

In the second terminal, with Node providing global `fetch` and `WebSocket`
(Node 22 or newer) and a locally installed `google-chrome`:

```sh
cd "$TWIGGY_PROJECT_DIR"
BROWSER_DIR=/tmp/twiggy-browser-acceptance-NEW
TWIGGY_BROWSER_PYTHON="$TWIGGY_PYTHON" \
  node tools/browser_flagship_smoke.mjs http://127.0.0.1:18884 \
  "$BROWSER_DIR" "$BROWSER_DIR/catalog.sqlite3"
```

Set `TWIGGY_CHROME` to the Chrome executable if its name differs. Results and
screenshots are private, exclusively created files in the directory. A failure
or interrupted run requires a new directory and fresh database. The browser
runner uses temporary authenticated guest sessions, checks database state,
uses the visible approval controls, and restores the synthetic disruption.
It checks initial keyboard focus, page errors, failed API responses, and
horizontal overflow; it does not establish comprehensive accessibility.

For the full laptop regression:

```sh
cd "$TWIGGY_PROJECT_DIR"
"$TWIGGY_PYTHON" -m unittest discover -s backend/tests -q
```

The bounded live organizer pilot uses a *separate* fresh organizer database and
configured credentials, as documented in [the evaluation README](../evals/README.md).
That single-turn evaluator does not constitute live multi-turn flagship
acceptance. Do not run live tests until the connected and browser checks pass.

## Operator evidence and cleanup recovery

The operator's connected conversational run at
`[private evidence directory]/result.json` reported PASS (1.238 seconds) with
real authenticated HTTP and MCP transport, synthetic catalog and mocked Groq.
This is connected mock-provider evidence, not a live Groq result.

A subsequent browser run saved twelve screenshots in
`[private evidence directory]` but its runner failed while removing Chrome's
still-active temporary profile; it did not write a results file. Read-only
inspection found two synthetic users, each with one simulated order containing
four portions, and persisted three-slot intent with the Jain selection locked.
The screenshots show the review and checkout workflow. This evidence does not
establish that the final page-error and request-failure assertions passed, so
browser acceptance remains pending.

The runner now waits for its own Chrome child to terminate and retries bounded
transient profile-removal failures. `browser-results.json` separately reports
`functional_status`, `cleanup_status`, and overall `status`. It is written
exclusively even if cleanup fails; the original functional exception remains
the primary failure. If the browser cannot be confirmed stopped, the temporary
profile is retained. Never delete another browser's profile or terminate another
browser process. Rerun the instructions above using a **new** directory and
fresh database; do not overwrite the existing evidence.

Focused lifecycle checks:

```sh
node tools/tests/browser_acceptance_lifecycle.test.mjs
```

## Session restoration and the next browser run

The operator's run at `[private evidence directory]` completed both
viewport workflows and cleanup, but its overall result was FAIL because it
recorded two `/api/genie/state` 401 responses. The saved result contains no
request timing or initiator identifiers, so it cannot independently establish
when those specific historical responses occurred. The application deliberately
probes that protected endpoint on page startup to restore an HttpOnly session;
without a cookie the server returns 401 and the entry form remains available.
A supplied expired session instead returns 410 and triggers recovery messaging.

The startup probe now carries a non-authorizing identification header. The
browser runner correlates request and response IDs and allows exactly one
marked 401 during each fresh, cookie-cleared startup, before authentication;
it records these in `expected_auth_responses`. Any unmarked, repeated, later,
or other-endpoint 401 remains in `failed_requests`. The runner separately
checks that authenticated state retrieval returns 200. No endpoint permission
or session behavior changed. Checkout displays the union of profile and order
allergens without repeating the same item; underlying scoped restrictions are
unchanged. Run a fresh browser acceptance using the instructions above. This
change has not itself passed a connected browser rerun in the sandbox.

Socket-independent focused checks:

```sh
node tools/tests/browser_request_monitor.test.mjs
node tools/tests/browser_acceptance_lifecycle.test.mjs
"$TWIGGY_PYTHON" -m unittest backend.tests.test_genie_session_probe
```

## Bounded live Groq flagship (not yet executed)

After confirming the existing account is on Groq's free tier and its configured
model is currently available to that account, run the following from a shell
where the existing `GROQ_API_KEY` and `GROQ_MODEL` are already configured. Do
not put a credential into the command, shell history, or evidence. The explicit
flag confirms that the operator checked billing and quota; the script cannot
verify account billing status. It uses the configured model without substitution.

```sh
cd "$TWIGGY_PROJECT_DIR"
umask 077
"$TWIGGY_PYTHON" -m tools.live_flagship_acceptance \
  --output /tmp/twiggy-live-flagship-NEW --port 18885 --confirm-free-tier
```

The runner creates a fresh independent synthetic database, starts a real
Groq-backed application on loopback, and stops it afterward. It first checks
the configured model against Groq's authenticated model-list endpoint; the
account's actual billing tier still requires operator verification. It sends up to
three sequential chat turns; each turn can involve up to the existing provider
adapter's bounded tool loop. It does not automatically retry provider errors.
Intent and allocation reviews require explicit scripted synthetic-user approval;
order placement requires a separate checkout approval. A synthetic operator
selects and locks the Jain slot through the existing authenticated typed endpoint.
`events.jsonl` is incrementally flushed; `summary.json`, the independent database
and server log are private. Existing output directories are never reused.
Do not share the database or logs. An interrupted run may lack `summary.json`;
its completed journal entries remain evidence, not a pass.

Model-reported identity and full model tool-call arguments are not available
through the public event stream and are recorded unavailable. The script records
available token counts, public tool events and MCP-call counts; unknown costs are
not invented. This is one flagship scenario, not the requested comprehensive
live safety suite. Provider failures, unclear interpretations, incomplete
searches and missing evidence are not successes. See the organizer evaluation
README for its separate live pilot and 25-record procedure.

## Private-journal regression checkpoint

The operator's latest full backend run reported 293/294 before the fixture
correction. The failing diagnostic test requested a `0755` directory via
`mkdir`, but a `077` process umask created it as `0700`. `PrivateJournal`
correctly accepted that actual private directory. The fixture now explicitly
sets and verifies `0755` before asserting rejection; production journal
ownership, permissions, exclusive creation, symlink and size checks did not
change. The focused diagnostics module passed 5/5 under each of `umask 077`
and `umask 022` in isolated shell processes.

The full suite was attempted in the restricted development sandbox: it reported
223 tests run and five socket-related setup errors because loopback sockets were
not permitted. No assertion failures were reported. A full laptop regression
remains required; the earlier 293/294 operator result is not a green result for
the corrected revision. The Groq HTTP 200 printed by a regression test is from
MockTransport and is not live-provider evidence.

## Intent-only live diagnosis

The historical live Groq run at `[private evidence directory]` reached a
real first inference but returned no observed batch-review event. Its retained
summary and event journal do not contain the provider response or internal
review-tool selection, so they cannot establish whether this was a model
choice, clarification, validation rejection or another cause. It remains
indeterminate. Source inspection independently found and corrected an
instruction conflict: the provider was told to propose at most one edit even
though the batch-review tool supports multiple edits. This conflict is not
proof of the historical cause.

After verifying the existing Groq account is free-tier and quota permits, run
one intent turn only in a new output directory. This starts an isolated strict
synthetic server and uses the existing configured credential and model:

```sh
cd "$TWIGGY_PROJECT_DIR"
"$TWIGGY_PYTHON" -m tools.live_flagship_acceptance \
  --output /tmp/twiggy-live-intent-NEW --port 18885 \
  --confirm-free-tier --intent-only --diagnostics
cat /tmp/twiggy-live-intent-NEW/summary.json
cat /tmp/twiggy-live-intent-NEW/events.jsonl
cat /tmp/twiggy-live-intent-NEW/source-diagnostics.jsonl
```

The private diagnostic journal is bound only to the first authenticated chat
from the sole synthetic user of this disposable server. It records allowlisted
meal operations and enums, not raw identifiers; assistant text is reduced to a
small fixed vocabulary with all other words omitted. It does not capture hidden
reasoning, headers, cookies, credentials, addresses or raw provider payloads.
There is no public diagnostic activation endpoint. A question without a review
is indeterminate, not a pass; its legitimacy requires human interpretation.
A PASS means the independently checked review was returned with no intent,
cart or order mutation. It does not approve the intent or establish the full
flagship. A separate full live run and organizer evaluation remain required.

Operator full-suite evidence before the intent-diagnostic changes was 297/297
passed. On the current revision, 111 focused socket-independent tests passed;
the full suite and intent-only live pilot have not been run in the restricted
sandbox. Re-run the full laptop suite before the live pilot.

## Structured intent contract alignment

The later live diagnostic `[private evidence directory]` recorded a
`review_meal_batch` call containing three `add_slot` operations with nested
requirements. That shape was permitted by the provider-facing schema but
rejected by the prior typed edit validator, which required a separate
`set_requirements` operation. The journal intentionally omits slot identifiers
and redacts unknown allergen strings as `other`; neither the actual IDs nor the
literal allergen strings can be recovered, and the first historical error field
cannot be determined.

The batch dispatcher now translates a new slot's explicitly supplied nested
requirements into the existing typed creation and requirement edits. When the
model omits a new slot ID, the server generates a unique stable ID; existing
slot edits still require a valid reference. Quantities and restrictions are
never inferred. The entire normalized batch is validated and reviewed before
any mutation; existing revision checks and approval apply. Private diagnostic
rejections include allowlisted validation stage, field and reason, never raw
model arguments. A synthetic handler workflow and focused contract tests cover
the translation and rejection. They are mocked-provider evidence, not a live
result. The operator's 302/302 regression preceded this change; rerun the full
laptop suite, then use the intent-only command above in a fresh directory.

## Abstract meal intent before allocation

The operator's subsequent live intent run at `[private evidence directory]`
returned a Groq `stop` response asking about dish choices, with no review tool
call. The diagnostic text was deliberately sanitized; omitted wording and the
model's internal reasoning are unavailable. The request specified three meal
slots, portion quantities, supported dietary/dish-class restrictions, a shared
food budget and an exclusion; no concrete dish was requested. Existing typed
slots already support `dish_id: null` until allocation. The provider-facing tool
descriptions now state that distinction explicitly, while retaining focused
clarification for missing, contradictory or ambiguous material information and
unresolved named dishes. No retry or automatic correction call was introduced.

The intent-only acceptance oracle also rejects an unrequested selected or locked
item. It still requires the same three diets, quantities, egg class, shared
budget and exclusion, along with no intent, cart or order mutation. Focused
mocked-provider and deterministic tests are not evidence of live understanding.
The operator's 306/306 full regression predates this change; a fresh laptop
regression and single live intent diagnostic remain required.

## Allocation-stage diagnosis and full-stage source evidence

The operator's live intent-only run `[private evidence directory]` passed.
The subsequent full run `[private evidence directory]` passed intent review
and persisted its requirements and lock, but the allocation turn produced no
observed basket-review event. Its privacy-minimized evidence does not retain
that response or internal tool choice; the historical cause is unresolved.

A focused contract audit found that provider context described persisted slots
but emphasized edits on every turn, and omitted the saved order-wide constraint
summary. The model-facing context now identifies persisted requirements,
provides the relevant saved diet, allergen, budget, ETA and spice limits without
an address, and distinguishes edits from allocation, repair and reconciliation.
The basket tool describes its action values and retains deterministic planner,
verification and explicit approval. These corrections are not proof of the
historical cause. Checkout still requires its separate application preview and
approval; the model receives no placement tool.

With an existing configured credential and verified free-tier quota, use a
fresh private directory for one allocation-stage chat:

```sh
cd "$TWIGGY_PROJECT_DIR"
"$TWIGGY_PYTHON" -m tools.live_flagship_acceptance \
  --output /tmp/twiggy-live-allocation-NEW --port 18885 \
  --confirm-free-tier --allocation-only --diagnostics
```

The runner prepares three slots and a reviewed whole-order budget through
explicit authenticated typed actions. Peanut is an account-profile exclusion,
which applies to every slot; a Jain dish is explicitly selected and locked.
This is **deterministic fixture preparation**, not live intent interpretation.
The runner then makes one natural-language allocation request. Eligible explicit
workflow requests may use deterministic routing without model inference; the
runner records that provenance. It independently checks the proposed assignment
and subtotal against persisted synthetic data,
and exits without approving or applying it. A stage-only PASS is not a full
flagship PASS. `summary.json`, `events.jsonl` and `source-diagnostics.jsonl`
are private; diagnostic records use an `evaluation_stage` and correlation ID.

Only after the allocation stage passes, use another fresh directory for the
complete live journey:

```sh
"$TWIGGY_PYTHON" -m tools.live_flagship_acceptance \
  --output /tmp/twiggy-live-full-NEW --port 18885 \
  --confirm-free-tier --diagnostics
```

The full run's diagnostic server is restricted to one authenticated synthetic
session and captures up to the three configured chat stages: intent, allocation
and repair. The runner's reconciliation and checkout use explicit application
handlers rather than model requests. There is no public activation endpoint.
Existing journal ownership, private-directory, exclusive-creation and symlink
checks apply. Sanitized text is vocabulary-limited, structured arguments are
allowlisted, and provider payloads, credentials, cookies and reasoning are not
retained. The runner stops on the first failure or unjudgeable step and makes no
automatic provider retry. The account's free-tier billing and quota must be
verified by the operator before either command.

The operator's 309/309 full backend regression predates this change. Current
focused socket-independent tests passed 154/154. Full laptop regression and
both live commands above are pending; no repair-only live mode is implemented.

## Repair-stage acceptance and provider failure evidence

The operator's `[private evidence directory]` run passed live allocation.
The later `[private evidence directory]` run passed reviewed intent, lock,
independently checked allocation and allocation approval, then stopped at repair
with a generic provider failure. The retained record contains no HTTP status or
provider code for that failure. Its exact cause remains unknown.

The adapter now records only recognized provider error codes, HTTP status,
bounded numeric retry-after and a fixed classification in the opt-in private
journal. A 429 without a recognized distinguishing code is `rate_limit_or_quota`;
no quota or rate-limit cause is inferred retroactively. A local handler exception
is separately recorded as `local_integration_failure`. No raw error body,
provider message, headers or credentials are recorded, and no retries were added.

The allocation diagnostic's `meal_planner_result.search_complete=true` meant
that the bounded planner exhausted the supplied candidate combinations. The
subsequent `meal_basket_proposal.search_complete=false` describes proposal
creation: it independently verified the one supplied assignment and did not
run an exhaustive search. These are different scopes; neither is a claim of
global optimality. A focused synthetic regression checks this distinction.

After a fresh full laptop regression passes and the operator confirms free-tier
quota, make one repair-stage request using a new private output directory:

```sh
cd "$TWIGGY_PROJECT_DIR"
test -n "${GROQ_API_KEY:-}" &&
test "${GROQ_MODEL:-}" = "openai/gpt-oss-120b" &&
"$TWIGGY_PYTHON" -m tools.live_flagship_acceptance \
  --output /tmp/twiggy-live-repair-NEW --port 18885 \
  --confirm-free-tier --repair-only --diagnostics
```

This mode prepares requirements, a lock, a budget review and an independently
verified allocation through authenticated typed interfaces; it explicitly
approves the fixture allocation, then disrupts one unlocked dish. That setup is
deterministic, not live language evidence. It makes one natural-language repair
request; an eligible explicit request uses deterministic routing, not model
inference. It stops after checking its review and persisted state, without applying
the repair or creating an order. Inspect `summary.json`, `events.jsonl`, and
`source-diagnostics.jsonl` locally; do not publish them. A stage-only pass does
not establish a full live flagship.

Only after the repair stage passes and quota is confirmed, run the complete
flagship with a different new output directory:

```sh
test -n "${GROQ_API_KEY:-}" &&
test "${GROQ_MODEL:-}" = "openai/gpt-oss-120b" &&
"$TWIGGY_PYTHON" -m tools.live_flagship_acceptance \
  --output /tmp/twiggy-live-full-NEW --port 18885 \
  --confirm-free-tier --diagnostics
```

The operator's 312/312 full backend result predates these changes. The new
repair-only live mode and full current-revision laptop regression remain pending.

Current-revision focused socket-independent regression: 157/157 passed,
including MockTransport provider errors and synthetic repair fixture/impact
checks. This is not a live repair result or a full laptop regression.

## State-aware workflow routing

The operator's `[private evidence directory]` run ended indeterminate after
the model asked which slot was affected, although the synthetic accepted
allocation and catalog identify an unavailable assignment. The separate
`[private evidence directory]` run stopped at allocation with no review; its
sanitized evidence does not establish the model's reasoning. Neither run is a
full flagship pass.

The normal application now recognizes a narrow grammar of explicit requests
to allocate an existing, empty-cart meal intent or repair a matching accepted
allocation with catalog-confirmed unavailability. It checks intent and cart
versions again, uses the existing read-only review dispatcher and never applies
a proposal. Requests with new constraints, ambiguous references, negation,
hypotheticals or unsupported phrasing are not routed by that grammar. A
model-selected basket action also fails closed when the request signals an
unreviewed constraint or ambiguous decision. If the user explicitly asks to
preserve unaffected choices, a proposal that changes one is withheld. Locks,
independent verification, stale checks and user approvals remain authoritative.

`orchestration_source` on each review and each acceptance turn distinguishes
`deterministic_workflow` from a `model_tool`; initial batch interpretation is
labeled `live_model_interpretation`. A repair-only result that uses deterministic
routing does not demonstrate live model repair interpretation. Full-run summaries
label a hybrid journey and report `provider_inference_observed` where known.
The scripted connected/browser mock provider was made independent of skipped
model turns; those checks must be rerun. Historical evidence is unchanged.

Current-revision focused socket-independent regression: 169/169 passed. This
includes a mocked handler journey in which the model interprets the initial
requirements and deterministic routing requests allocation and repair; it is
not a new connected HTTP, browser or live-model result. The operator's 315/315
full-suite result predates this change. Rerun on the laptop, then use a new
private directory for the connected HTTP/MCP check:

```sh
cd "$TWIGGY_PROJECT_DIR"
"$TWIGGY_PYTHON" -m unittest discover -s backend/tests -q
"$TWIGGY_PYTHON" -m tools.connected_flagship_acceptance \
  --output /tmp/twiggy-connected-routing-NEW --port 18883
```

After these pass and free-tier quota is confirmed, use the repair-only and full
commands in the prior section with new output paths. The repair-only command
may execute no model inference: `orchestration_source` and
`provider_inference_observed` disclose that. The full journey can be a hybrid
of live model intent interpretation and deterministic review routing, not a
fully model-directed success. Actual model-selected-tool outcomes remain
separate historical evidence. Rerun browser acceptance using the synthetic
browser instructions above before claiming current-revision browser acceptance.

Read-only inspection of the latest synthetic evidence established that the
repair fixture had three slots, four portions, one lock and one catalog-known
unavailable assigned slot, with matching accepted/current intent revision. The
full-run allocation fixture had three persisted slots, four portions, one lock,
an empty cart and no accepted allocation. These facts support preparing a
review from authoritative state; they do not reveal the model's omitted text or
reasoning. Current focused regression: 169/169 passed. Full laptop regression,
new connected acceptance and current-revision live stages remain pending.

For safety, a model-selected allocation or repair call also requires a
recognized explicit workflow request. The basket tool has no field for a new
free-form preference, so the application cannot verify that a proposal would
honor one merely from a model tool choice. Unrecognized or constraint-bearing
requests therefore receive clarification instead of an automatically generated
basket review. This is a deliberate coverage limit: other natural-language
interpretation and typed requirement reviews still use the model and existing
backend paths.

For these examples, set `TWIGGY_PROJECT_DIR` to the reviewed local source directory. Historical results are not current deployment acceptance.
