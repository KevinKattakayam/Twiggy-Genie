# Twiggy Genie

Twiggy Genie is a simulated food-ordering assistant. It verifies catalog facts,
maintains persistent carts, and requires customer approval before checkout.
Customers can order through chat or use a remote Streamable HTTP MCP client.

V54 verified a local journey with a live Groq turn and chat-driven item selection.
The customer reviewed a Jain, peanut-excluding request with a ₹499.99 whole-order
limit, selected an eligible ₹200 dish, approved cart review and checkout, tracked
the simulated order, and cancelled it. The connected organizer run attempted 25
unique original cases and recorded 25 indeterminate outcomes. External HTTPS
acceptance and device-based voice acceptance are pending.

V55 attempted all 40 original organizer intents across two immutable source
snapshots. The combined results were 22 verified successes and 18 indeterminate,
with no observed constraint violations, unauthorized effects, or duplicates.
The 41 attempts included one repeated venue case and recorded 118 MCP calls.
Across the 40 unique cases, mean latency was 1.067 seconds, p50 0.772 seconds,
and p95 2.600 seconds. Five turns reported 24,954 input and 2,267 output tokens.
Authoritative cost was unavailable. Two independently authored continuations
completed chat-driven simulated orders through cancellation. These results are
provisional and require independent review where outcomes remain indeterminate.

The historical live baseline for 40 original first turns recorded 15 verified
outcomes and 25 indeterminate outcomes. Follow the [evaluation instructions](evals/README.md)
to reproduce a private run and the [deployment guide](docs/DEPLOYMENT.md) to
validate a staging origin. See [architecture](ARCHITECTURE.md) for the application
and its trust boundaries. Version-specific results below describe their respective
checkpoints.

An authorized organizer v1 archive can be imported privately. The adapter and
its limitations are documented in [catalog adapters](docs/CATALOG_ADAPTERS.md).
Item availability is absent, so strict import fails closed for ordering. The
explicit `--availability listed` import mode assumes listed items are available
in the simulator, not live stock; the synthetic fixture remains the default
development catalog.
The supplied 40 intents have not yet been officially evaluated.

## Setup and run

Python 3.12 is tested. From this directory:

```sh
python3 -m venv /tmp/twiggy-venv
/tmp/twiggy-venv/bin/pip install -r requirements.lock
TWIGGY_PROVIDER=demo TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp /tmp/twiggy-venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8001 --no-access-log
```

`TWIGGY_DEV_DB` optionally sets the SQLite file path (default: `twiggy-dev.sqlite3` in this directory). Startup creates the development tables. For Genie, `TWIGGY_MCP_URL` is the server-reachable MCP URL (the local default is `http://127.0.0.1:8001/mcp`); its origin must also serve `/api/eval/token`. `TWIGGY_PROVIDER=demo` enables the limited deterministic script. For OpenAI Responses set `TWIGGY_PROVIDER=openai`, `OPENAI_API_KEY` and an account-accessible `OPENAI_MODEL`; current-source live acceptance remains open. Do not put secrets in browser code. Never expose this development service publicly without addressing unauthenticated eval-token issuance, rate limits, token lifecycle and deployment controls. The SDK's localhost host/origin protection is enabled; deployment requires explicit, tested host/origin settings, HTTPS and a deployment authentication design.

```sh
curl -X POST http://127.0.0.1:8001/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Pune","budget":500}'
```

Each successful request creates a new user; send the returned secret as `Authorization: Bearer <token>` to `http://127.0.0.1:8001/mcp` (exact path, no trailing slash). Never publish the token. `GET /api/profile` accepts the same bearer token. The SDK's Streamable HTTP client can connect as follows, after assigning the token locally:

```python
import asyncio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    token = input('Evaluation token: ')
    async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as http:
        async with streamable_http_client('http://127.0.0.1:8001/mcp', http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                print(await session.list_tools())
                print(await session.call_tool('search_restaurants', {}))

asyncio.run(main())
```

## Hosted Genie with Groq

Set `GROQ_API_KEY` in your shell environment or secret manager. Confirm
your Groq organization is on the Free plan and has access to the model you
select. The documented starting candidate is `openai/gpt-oss-120b`, which
supports local function calling. Account access and quota can differ. The
application does not silently select another model or provider. Any OpenAI
fallback requires explicit configuration and remains subject to safety and
resource-admission checks.
[Groq model documentation](https://console.groq.com/docs/model/openai/gpt-oss-120b)
and [rate limits](https://console.groq.com/docs/rate-limits).

Genie reads the key from the Uvicorn process environment. The app does not
load a project `.env` automatically. For a local Bash launch, use your configured
secret manager or enter your **existing** key into a hidden prompt:

```bash
read -rsp 'Existing Groq API key: ' GROQ_API_KEY
printf '\n'
export GROQ_API_KEY
```

Run the server from that same shell. If Codex will launch the server, start
Codex from the configured shell so its child process inherits the variables.
If you launch Uvicorn yourself, Codex can run the loopback acceptance client
without the key. The optional systemd example uses
`/etc/twiggy/twiggy.env`; copy no credentials into source files.

With the key available to the server, run from the project directory:

```sh
export TWIGGY_PROVIDER=groq
export GROQ_MODEL=openai/gpt-oss-120b
export TWIGGY_MCP_URL=http://127.0.0.1:8001/mcp
/tmp/twiggy-venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8001 --no-access-log
```

Set `GROQ_MODEL` only to an account-accessible, tool-capable model. Use an
isolated `TWIGGY_DEV_DB` for acceptance. The app caps each chat turn at four
model-requested tools and five provider requests, with 1,024 completion
tokens per request. Each provider request has a 20-second wall-clock deadline
alongside its HTTP connect and read timeouts. Model text is chunked via SSE
after each response. A 429 stops the turn without automatic retry. A 401 stops
further Groq requests in that process until restart. If a cart write loses its
response, Genie stops the tool loop and refreshes the cart for review. If a
write was confirmed before a later provider failure, Genie reports the earlier
success. Equivalent edit retries with explicit defaults or a changed cart
version are suppressed within one model turn. OpenAI Responses remains
an explicit `TWIGGY_PROVIDER=openai` option. The deterministic provider
remains available as `TWIGGY_PROVIDER=demo`.

For live verification, create a vegetarian development profile in Pune with
a peanut restriction and ₹500 budget. Ask Genie to find and add one Jain dal
rice, then ask “Make it two.” Check that the tool activity confirms MCP calls
and the cart shows two portions and ₹400. Ask to replace it with groundnut
curry. If the model declines before calling a tool, record that separately
from an actual backend rejection. There should be no prohibited item or
order. The chat SSE `done` event includes MCP call count and available
provider input/output token counts. Record elapsed time per turn and use
actual account billing data for any cost claim. The current process lacks Groq configuration. Operator-reported live Groq observations are recorded below.
The Groq tests substitute Chat Completions responses, including one flow with
real local MCP and a rejected swap.

An earlier local run passed 71 regression tests, including eight mocked Groq
adapter tests and a mocked-provider flow over real local MCP. A separate
official SDK probe passed discovery, isolation, simulated checkout, retry and
cancellation. The deterministic Genie HTTP evaluation passed 9/9 synthetic
cases and the direct-MCP evaluation passed 8/8, both with zero observed
constraint violations. Installed headless Chrome passed the deterministic
provider flow at 1280×900 and 390×844, including the mobile lost-response
recovery. No Groq account usage or cost was measured.


An operator reported a live Groq rerun using the synthetic catalog. “Find
and add one Jain dal rice” produced successful search, cart check and update
events, with one d4 item at 20,000 paise. It took 5.16 seconds and reported
3,589 input and 558 output tokens. “Make it two” produced successful cart check
and update events, and the assistant reported two portions. The cart contained
two d4 items at 40,000 paise. It took 2.36 seconds and reported 2,593 input
and 289 output tokens. Provider was Groq; the model ID and cost were not
reported. A separate direct peanut-conflict request was rejected with the cart
unchanged. This was not a model-driven allergen conversation.

A later operator-reported Groq contract check seeded one Jain dal rice and
asked “Please change the dal rice to two.” The quantity stayed at one. The
recorded turn took 1.868 seconds, reported 837 input and 387 output tokens,
one MCP call and no tool outcomes. The assistant text was not captured, so the
reason for the missing model tool call is unknown. The fixture's saved ₹499.99
budget and restrictions permit two portions at ₹400. Genie now supplies a
fresh, minimal authenticated MCP cart snapshot to Groq for recognized quantity
edits, without addresses or credentials. It distinguishes application reads
from model-selected tools and does not claim an unconfirmed cart update. The
operator check reports whether assistant text was present, safe tool outcomes and
allowlisted synthetic cart state. Mocked-provider tests reproduce the no-tool
shape and exercise the separate successful and budget-rejected paths.

The operator subsequently reported a completed live Groq contract check on
synthetic data: the quantity changed from one to two, an ambiguous quantity
request produced a clarification, and a profile peanut restriction blocked a
conflicting item after the order-only exclusion was removed. No order was
placed. The quantity turn had a rejected model-selected `add_to_cart` followed
by a successful one; the ambiguous turn also had a rejected model-selected
`add_to_cart` before the question. The recorded evidence does not establish
either rejection reason or whether those rejected calls reached MCP. The
quantity and ambiguity turns used the model; contract and restriction reviews
were application-controlled, and the conflicting-item check was a direct
cart request. The model ID and cost were not independently reported. This was
not an official evaluation.

An earlier operator run had a rejected cart update followed by a successful
one, and the assistant described only the failure. The response fix has mocked
regression coverage. That rejection sequence did not recur in the reported
rerun, so the rerun did not exercise that recovery branch. The captured event
trace contained no tool arguments, rejection reason or independent HTTP
request log. The code routes Genie tools through its authenticated MCP SDK
client; the original live HTTP exchange was not independently observed.
These synthetic cases are not official organizer evaluations.

A further operator-reported Groq run added paneer rice bowl (d1 ×1,
₹249). When asked to swap it for groundnut curry, Genie declined and left
the cart unchanged; no cart update was attempted in that turn. A subsequent
swap to Jain dal rice succeeded (d4 ×1, ₹200). “Make it two” and a following
ambiguous request encountered a Groq rate/quota error and left the cart at
d4 ×1. Those two intended behaviors remain unassessed.

An operator later reported a successful live Groq ambiguity check with the
synthetic catalog. The setup verified two eligible dishes, one of each.
After “Make it two,” Genie asked which dish or dishes were intended and the
cart remained unchanged. No provider error appeared. The reported latency was
0.86 seconds, with one MCP call, 554 input tokens and 84 output tokens.
This passes that specific scenario; it does not establish general ambiguity
handling or an official organizer evaluation. The model ID and cost were not
reported.

After quota is available, run `python -m tools.groq_ambiguity_check --url
http://127.0.0.1:PORT` against an isolated local Groq server, replacing PORT.
The script creates a fresh synthetic profile, verifies two eligible items, then
makes one model request. It reports bounded indicators without printing raw
model or tool text. A provider error blocks assessment; an observed question
and unchanged cart still require a private relevance review.

An earlier local regression run passed 75 tests, including a real local MCP
SDK check that Genie filters menu results against saved request constraints.
The local SDK checkout probe passed. The deterministic Genie evaluation passed
9/9 synthetic cases and the direct-MCP evaluation passed 8/8. Headless Chrome
passed the deterministic checkout and recovery flows at 1280×900 and 390×844.
The desktop preview and mobile high-value approval screenshots were inspected.
No new live Groq or organizer evaluation was run.

The latest acceptance run passed 76 regression tests on SQLite, the local
official MCP SDK probe, 9/9 deterministic Genie HTTP synthetic cases and 8/8
direct-MCP synthetic cases. Headless Chrome passed the deterministic flow at
1280×900 and 390×844. The desktop preview and mobile high-value approval
screenshots were inspected. No official intent, external HTTPS or new live
Groq test ran.

When an order is displayed, the browser opens an owner-scoped SSE stream.
The server reads simulated status through the authenticated MCP tracking
tool and sends the current timeline and changes. The connection closes at a
terminal status and reconnects periodically. The browser also polls every ten
seconds as a fallback. Neither path places or cancels orders. Order status
is derived from persisted timestamps. A restart ends the browser session;
account users can sign in and reopen order history. Read-only recovery rules
still apply to an unknown placement.

Account order history offers a “usual” only for a single-item order repeated
at least twice among the most recent 100 non-cancelled orders. Highest count
wins; ties favor the most recent order, then dish ID and quantity. Adding the
suggestion requires the user to click a button. The existing MCP cart update
then revalidates the live restaurant, availability, profile and request
restrictions, price, budget, ETA and cart version. The suggestion is a history
record, not a guarantee that the item remains eligible. Multi-item usual
orders and an assistant-triggered suggestion are not implemented.

Genie offers reviewable basket and repair proposals from the recommendation
cards. The UI starts with two slots and supports up to four, with up to 20
selected candidate dishes per slot. The project-designed `POST /api/genie/proposals` endpoint also
accepts one to four explicit dish-ID slots, with up to 20 IDs per slot. It
checks at most 1,000 combinations. A complete known repair search ranks by
total absolute quantity change, then literal shared dish-name words, same
restaurant, same listed cuisine, known unit-price difference, total price and
stable IDs. Each added dish is independently compared to its strongest removed
dish; these are ranking hints, not verified semantic, ingredient or spice
similarity. Hard policy and full-basket checks run first. The first 19 repair
candidates are prioritized by the same recorded hints before truncation. An incomplete
or uncertain unsuccessful search returns UNKNOWN. The UI compares the old and
proposed cart and requires an explicit button action.

When a tool search yields no results, the UI can review possible changes
to one saved budget or ETA limit. The evaluator examines at most 200 matching
synthetic catalog entries using the last search tool's literal query, cuisine
and minimum rating. Results identify whether the literal text matched the dish
name, restaurant name, both names, or the combined text. Search-only price or ETA filters cannot yet be safely
mapped to an order limit and prompt clarification. Spice and semantic
relevance are not established by this search. A narrow rule recognizes an
explicit count immediately before the searched text, such as “two paneer”
or “3 portions of paneer.” Some other quantity expressions prompt a question;
unrecognized wording may still be interpreted incorrectly. The review shows
how many additional portions its total assumes. The model's search fields can
misinterpret the user's intent; the review displays the query and cuisine so
the user can verify them. Accepting a change does not add a dish. A profile
default budget can become an order-specific override; the profile is unchanged.

Genie validates the retained search evidence before offering a review. The
original MCP `query` remains unclassified and can match either name. Optional
`food_query` and `restaurant_query` fields apply separate case-insensitive
literal name filters, both in search and in alternative reviews. Genie checks
that model-selected field values occur literally in the current user message;
that check does not prove the model assigned their meaning correctly. The
review displays the separate filters so the user can check them. It records the saved profile and request
restrictions, whole-order budget source, ETA and recognized portion count;
spice is unknown and the profile city remains enforced by the MCP server.
An additional search-only price or ETA filter still requires clarification.
The representation is evidence from a tool call, not a guarantee that a model
understood the user. For recognized “food for two” wording Genie asks for a
portion count before a model-proposed cart edit. For explicit mild/spicy or
spice-level requests it reports that the development catalog lacks structured
spice data; other wording may not be recognized.

When a model proposes both separate name filters, Genie requires a narrow
literal “dish at/from restaurant” relationship in the current message;
otherwise it asks which is which. Valid paraphrases can require clarification.

For Groq and OpenAI tool calls, Genie also checks a limited set of explicit
cart edits such as “add two more paneer” and “make it two” against the current
cart. Incremental and absolute quantities must match the model's proposed
operation. If multiple items could be the target, Genie asks which item; a
unique item-name reply may complete the change only while the original cart
version remains current and within five minutes. The check is deliberately
limited to recognized wording and literal item-name matching; it does not
guarantee interpretation of arbitrary phrasing. A cart change, session loss or
restart requires a new request. The normal commerce policy still applies.

A review proposal expires after five minutes and is bound to the user,
conversation revision, server process, and the cart, profile and catalog
snapshot. A new conversation turn, replaced session or server restart makes
an old conversation-scoped proposal unusable. Acceptance rechecks the snapshot and
applies the cart or constraint update in a single SQLite transaction. The
existing `add_to_cart` MCP tool accepts optional `proposal_id` with a
`dish_id` string; this is a project schema, not an organizer-specified one.
Genie only sends that argument after an explicit UI action and does not offer
proposal application to the model. Direct external MCP callers are responsible
for their own human-consent interaction. Applying a proposal never places an
order; checkout still requires a fresh preview and approval.

The cart's **Change order budgets** controls can explicitly set a whole-order
budget and a separate maximum price per dish, in whole rupees. Both apply to
the modelled item total: the per-dish cap checks each unit price, while the
whole-order cap includes all cart quantities. Fees and taxes are not modelled.
The per-dish cap persists with the cart, is displayed in preferences, and is
checked in search, menu, mutations, proposals, preview and placement. A
successful budget change increments the cart version and invalidates prior
previews. The UI shows a user- and state-bound review before applying any
budget change, including clearing a per-dish cap;
placing an order clears the order-specific limits. Model tool calls cannot
change the per-dish cap or invoke the budget-only operation. For a conservative
set of requests containing explicit numeric currency and scope, chat creates
the same review without changing the cart. For example, “₹200
each, but ₹500 for everything” reviews both limits; “under ₹300 total” means
at most ₹299.99. If the scope is unclear, a pending question retains the amount
for five minutes; “total” or “per dish” opens a review, never an automatic
change. It is user-, conversation- and state-bound and is discarded on restart.
A clear unmarked amount after a budget operator, such as “under 350”, is read
as INR because INR is the only currency modeled by this India-specific app and
catalog. The same strict-bound and scope rules apply: “under 350” asks whether
the cap is for the whole order or each dish, while “under 350 total” proposes
₹349.99. This is still only a review until the user confirms it.
A bounded mixed request can retain a literal dish and optional restaurant,
vegetarian/Jain filter, explicit portion count, supported allergen exclusions,
and ETA limit. Breakfast/lunch/dinner/dessert wording is retained as catalog
context where parsed, but the organizer catalog has no meal-occasion or dish
category field. After the exact budget review is approved, Genie browses only
eligible dishes and labels them as unverified for that category. No item or
order is placed by budget approval. The reviewed budget and recognized request
diet, allergen, ETA and unverified spice restrictions commit together in one
SQLite proposal transaction via authenticated MCP. Quantity remains search
context. Unknown ETA cannot satisfy a hard
limit, and unverified spice blocks matching and checkout until the user
reviews numeric bounds or explicitly removes it.

Organizer data also supports numeric current-order spice constraints. The user
can review a minimum and/or maximum on the documented 1–5 scale; accepted
bounds persist with the active cart and apply to MCP search/menu, add, swap,
repair, preview and placement. Missing, malformed and source value 0 remain
unknown and cannot qualify. A catalog spice change invalidates existing
previews and proposals. The profile is unchanged; removing the order-only
spice bound has its own state-bound review. After a combined request is
reviewed, a customer can answer the pending “spicy” question with numeric
bounds in chat or the continuation control, review the change, and resume the
original search without adding an item. This catalog field is not an ingredient or cross-contact
claim. Migration 009 adds the order-bound table; older binaries do not enforce
it, so rollback requires stopping traffic and reconciling active carts and
previews.

Current-order diet, each individual order-only allergen, ETA and spice can be
removed through separate state-bound reviews. Bounded explicit chat requests
such as “remove the groundnut exclusion for this order” open the same review;
chat never approves it. Unspecified profile-versus-order scope, negation or
multiple changes produce clarification. This is a conservative application rule,
not evidence of general model interpretation. The profile remains authoritative:
removing an order-only restriction never removes the profile's diet or allergens.
Emptying a cart keeps its current-order restrictions; successful simulated order
placement clears them for the next cart and preserves them in the order
snapshot. Restrictions survive restart and sign-in. Profile changes revalidate
the cart and may clear conflicting items, but do not clear order restrictions.

Before applying a review, the application records an account-scoped pending
attempt. Its commit outcome is recorded in the same transaction as the change.
If the response is lost, use “Check order change”: it reads the owner-scoped
cart and outcome without replaying any write. An absent result remains unknown
while the proposal can still commit, and cart/profile/checkout writes are
blocked. After expiry a SQLite write lock is acquired without changing data;
it waits for an in-flight writer, and a subsequently started proposal cannot
pass its expiry check. Only then can absence be reported as not applied. An
unavailable database remains unknown. A signed-in account can recover after a
restart; a temporary development session cannot be restored after its session
is lost. This guarantee assumes the app and MCP share the same SQLite database
and clock. It is not an exactly-once delivery claim.
The interpreter covers only bounded explicit wording, not general semantics;
unsupported or ambiguous phrasing needs clarification or a new request. Relative changes,
negations and unsupported language require
clarification or the explicit controls. The interpretation is deterministic
application code, not a claim of general language understanding; verify the
review before confirming.
Explicit “remove the per-dish budget” also creates a review. Removing the
whole-order default is not supported; set another order-specific limit
instead. Repeat any separate food request after reviewing the budget.
Alternative reviews can propose whole-order or ETA changes only;
they preserve the per-dish cap.

SQLite migration `004_per_item_budget.sql` adds a separate table without
rewriting existing carts. Back up before upgrading; `python -m tools.migrate`
applies the migration ledger. Earlier previews fail revalidation after this
upgrade because their snapshots lack the new constraint field. Older software
does not enforce this cap: do not roll back to it with active per-dish limits
without reconciling those carts and obtaining authorization. Restoring an old
database can also lose later orders and recovery records.

An earlier local full regression run passed 93 tests. The real local MCP
SDK probe passed, as did 9/9 deterministic Genie HTTP and 8/8 direct-MCP
synthetic evaluation cases. Desktop and mobile Chrome flows passed. Desktop
exercised basket review, explicit application and cart editing; mobile
exercised the existing high-value approval and recovery flow. The focused
backend restart test reconnected to an SSE terminal status after signing in.
A full browser lifecycle across restart and browser acceptance of no-match and
repair proposals remain open. No new real-provider or official evaluation ran.

An earlier local run passed 97 regression tests, the official MCP SDK probe,
9/9 deterministic Genie HTTP and 8/8 direct-MCP synthetic cases. Desktop
Chrome reviewed and applied a basket and repair. Mobile Chrome reviewed,
declined and accepted a relevant budget alternative, and rejected an old
review after an unrelated chat turn. The desktop browser observed ACCEPTED,
then after an isolated server restart and account sign-in reconnected and
observed DELIVERED. Test-only database timestamp changes advanced the
simulator. This does not establish real delivery or real-provider behavior.

An earlier local run passed 100 regression tests, the official local MCP SDK
probe, 9/9 deterministic Genie HTTP and 8/8 direct-MCP synthetic evaluations.
Desktop Chrome covered basket and repair review and a controlled simulated
status transition across server restart and sign-in. Mobile Chrome covered
restaurant-name and dish-name no-match reviews, decline, stale review and
explicit budget acceptance. The simulator's stored timestamps were adjusted
for the restart check. No new live provider or official organizer evaluation
ran.

An earlier local run passed 106 regression tests and the local official MCP
probe. The deterministic Genie HTTP evaluation passed 9/9 and the direct-MCP
evaluation passed 8/8 synthetic cases. The first evaluation during this
change reported 8/9 because the demo search branch emitted a recommendation
event for a time-constrained request before reaching its unsupported-time
guard. The guard ordering was corrected and the scenario rerun. Desktop and
mobile Chrome checks passed, including a two-portion review and controlled
SSE restart. No new live provider or official organizer evaluation ran.

An earlier local run passed 109 regression tests, the local official MCP SDK
probe, 9/9 deterministic Genie HTTP scenarios and 8/8 direct-MCP synthetic
scenarios. The mocked provider and local MCP tests cover a multi-item quantity
clarification and incremental versus absolute edits. Desktop and mobile Chrome
smoke checks passed with the deterministic provider, including a controlled
SSE restart; they did not exercise the new guard with a live model. No new
live provider or official organizer evaluation ran.

An earlier local run passed 112 regression tests, the local MCP SDK probe,
9/9 deterministic Genie HTTP scenarios and 8/8 direct-MCP scenarios. The
installed Chrome smoke passed on desktop and mobile with the deterministic
provider, including a controlled simulator restart. The new model-directed
clarification guards have mock-provider and local MCP coverage; they have not
been exercised with a live model or through a model-driven browser session.

An earlier local run passed 114 regression tests, the local MCP SDK probe,
9/9 deterministic Genie HTTP scenarios and 8/8 direct-MCP scenarios. The
separate-name filter review was tested with the local official MCP client;
desktop and mobile Chrome smoke used the deterministic provider and did not
exercise a model selecting those filters. No new live provider or official
organizer evaluation ran.

An earlier local run passed 120 regression tests, the local official MCP SDK
probe, 9/9 deterministic Genie HTTP scenarios and 8/8 direct-MCP scenarios.
Desktop and mobile Chrome exercised the new budget review and keyboard focus
with the deterministic provider. No new live-model or official-data run was
available.

An earlier local run passed 125 regression tests, the local official MCP SDK
probe, 9/9 deterministic Genie HTTP scenarios and 8/8 direct-MCP scenarios.
Desktop and mobile Chrome exercised conversational budget clarification,
review, decline and confirmation using the deterministic provider; desktop
also rejected a review after a cart change. The budget interpreter is shared
application code and did not call a real model in this run.

An earlier local run passed 128 regression tests, the local official MCP SDK
probe, 9/9 deterministic Genie HTTP scenarios and 8/8 direct-MCP scenarios.
Desktop and mobile Chrome exercised the scope follow-up, exact review and
mixed-request reminder with the deterministic provider. No new real-model or
organizer-data evaluation ran.

The latest local run passed 166 regression tests and the local official MCP SDK
probe. The expanded deterministic Genie HTTP evaluation passed 16/16 synthetic
scenarios with zero observed violations across 16 cases, 4.25 chat MCP calls
per case and 0.676 seconds average scenario latency. The direct-MCP synthetic
evaluation passed 8/8 with zero observed violations across eight cases. These
used no model provider. Desktop and mobile Chrome exercised chat-triggered
restriction review, profile enforcement and a deliberately dropped response
followed by read-only recovery. One earlier browser run hit a test-harness page
reload race; the wait was fixed and the checks reran. No new real-model or
organizer-data evaluation ran.

## Connected Genie development UI

Open `http://127.0.0.1:8001/`. The connected interface shows a sample prompt before entry, with a guest development session or account sign-in and creation. After entry, prompt chips fill the composer for review; send the message to start a real application request. Results show server-supplied menu facts with an abstract illustration, not a dish photo. Unknown ETA and allergen data remain labelled, and menu metadata cannot rule out cross-contact. The cart shortcut links to editable server-derived items and the review flow. Profile settings and order history remain below the conversation for account users. Create an account with a username, password and delivery profile, or use the separate temporary development entry. Sign in again after a server restart to view recent orders. Profile settings update city, address, diet, allergens, budget and optional demo coordinates. Updating them invalidates pending approvals and clears the cart if its items conflict with the new profile. The labelled development entry creates a fresh eval user server-side; an HttpOnly SameSite cookie identifies the temporary server session, while its MCP bearer token stays on the server. Search and cart edits, preview, placement, tracking and cancellation use an SDK client over the configured HTTP `/mcp` endpoint. The older root-level static concept files are retained but are not the application entry point; the original concept image is not present in this workspace.

For manual UI cart edits, a browser marker is saved before a version-bound
request. If its response is interrupted, the UI pauses further edits and
offers **Check current cart**. That action uses authenticated MCP to advance
the cart version without changing items or restrictions. SQLite serializes the
check with an in-flight write: an earlier versioned edit either completed before
the check or will be rejected as stale. The displayed cart is an observation,
not proof of which operation caused a change. The check invalidates previews;
it does not replay the edit. A repeated check can advance the version again.
The marker is shared by same-origin tabs and survives reload. An account user
can sign back in after restart on the same browser and database. A temporary
user cannot reauthenticate after session loss, and clearing browser storage
loses the reminder. The marker has no automatic expiry; the app removes it
after a confirmed response or successful check. Other clients can still make their own changes; unversioned
external MCP operations are not fenced by this guarantee. This is not a durable
per-operation journal or proof that a particular edit committed.

Guests can explicitly opt into the synthetic Pune delivery point when starting
a temporary session. The optional point is sample data, not the user's location;
it permits an illustrative ETA against the synthetic catalog. Without that
choice, a guest's ETA remains unknown. The option is rejected for other cities
and requires Genie and MCP to use the same SQLite database. The evaluator token
request body is unchanged. A started temporary session cannot edit this point;
start a new temporary session or use an account profile to change coordinates.

Recommendation cards include server-derived eligibility checks using supplied diet and allergen metadata; they cannot establish cross-contact absence. The `demo` provider is a deterministic script, **not a model**. It supports showing sample dishes, “make it two” for a single cart item, and a limited explicitly named “swap X for Y” command. It does not understand general language or verify spice/ETA requests. `openai` uses the Responses API with a bounded tool-calling loop and server-side credentials, but it has not been tested with a working key/model. Set `TWIGGY_GROQ_STREAMING=1` to show bounded tentative text while Groq responds. The interface replaces it with the checked final response. Chat shows actual MCP activity without tool arguments or results, and refreshes the authoritative cart after interruption or reconnect. The model is never offered `place_order`; only explicit UI approval actions can trigger it. The model may still misunderstand request-specific constraints; do not rely on unverified natural-language interpretation as a safety guarantee.

The Groq meal workflow can propose a reviewed batch of slot edits and request a
reviewed allocation or repair. A slot may require an explicit listed dish
class (`veg`, `egg`, or `meat`); an eggetarian diet alone does not require an
egg-class dish. The independent verifier checks that class against current
catalog metadata. It does not establish ingredients or kitchen cross-contact.
The multi-meal handler workflow is exercised with mocked Groq and mocked MCP
transport; this is not connected browser or live Groq evidence.

A preview is held in the server session and shown without its confirmation ID. The normal approval and the high-value approval use different request stages; repeating the first stage cannot count as the second. Any chat or cart action invalidates the pending approval. Backend checkout revalidates the underlying cart and confirmation. A lost placement response is reported as unknown rather than retried automatically. Use “Check outcome” to perform a read-only, user-scoped confirmation lookup; if no order is found, the outcome remains unknown and further cart/checkout actions are blocked in that session. This lookup never places an order. Sessions and conversation history are in process memory; restarting logs the user out and discards pending approval. Immediately before placement, the app stores hashes of the browser session and confirmation, scoped to the authenticated user, for 24 hours. With the same browser session cookie and database, “Check outcome” can look up the simulated order read-only after restart. A missing order is still unknown, not proof that placement failed. The recovery capability cannot approve, cancel, or place an order and does not restore the session. If the cookie is cleared, expired, or the database changes, recovery is unavailable; do not assume a previous placement failed. This local capability is not a substitute for real login. The app and MCP endpoint must use the same SQLite database; placement fails closed if token and confirmation cannot be verified there. Account sessions expire after eight hours and sign-out revokes the MCP credential. Passwords use salted scrypt through Python’s standard library. Account credentials and pending approvals use one application worker. Password recovery, throttling at the edge, cross-worker sessions and formal public deployment remain open. Do not expose this development app publicly.

## MCP tools and proposed arguments

The cart's **Find a replacement** action can also be used when an item is no
longer available and the current cart cannot pass checkout. It reads eligible
individual choices over authenticated MCP, then searches a bounded set of
same-restaurant baskets. It considers up to four current portions, up to 19
available candidates prioritized by the documented literal comparisons plus each original item, and at most 1,000
combinations. A review shows the before and after; only an explicit action
applies the state-bound proposal. The planner rechecks the complete basket,
and no proposal places an order. A completed minimum-change claim is limited
to the candidate set actually searched. A missing or truncated search is not
proof that no other solution exists. Invalid old carts can lack a reliable
previous checkout total. When all current catalog prices are known, an invalid
cart separately shows their listed subtotal and the proposed basket's difference
from those current listings; this is not a checkout quote or a historical price
change. If a listing is missing, the listed subtotal and that comparison remain
unknown. Missing prices and unverified spice also produce an unknown planner or
alternative result where they prevent an assessment. The catalog
disruption used by the browser test is a local synthetic database fixture,
not a restaurant control.

All eight tools work with synthetic development data. These schemas are our design, not organizer-provided schemas; the SDK publishes their typed input and output schemas. Each result has `status`, `message`, and `data`.

- `search_restaurants(query="", cuisine="", max_price_paise=null, min_rating=null, max_eta_minutes=null, food_query="", restaurant_query="", min_spice_level=null, max_spice_level=null)` and `get_menu(restaurant_id, min_spice_level=null, max_spice_level=null)` search the selected catalog. Numeric spice filters are optional project extensions; existing calls remain supported. Saved order bounds apply even when arguments are omitted.
- `add_to_cart(dish_id, quantity=1, operation="add", replace_dish_id=null, budget_paise=null, request_allergens=null, max_eta_minutes=null, reset_constraints=false)` supports `add`, `set`, `remove`, and `replace`. For replacement `dish_id` is the new item and `replace_dish_id` is the old one. `set` quantity zero removes an item. The old `dish_id` plus optional `quantity` call remains supported.
- The project-specific `add_to_cart` operation `fence` uses an empty dish ID and default arguments to advance only the authenticated user's cart version. It invalidates old versioned edits and previews; it does not reveal which edit applied. Genie exposes it only through its user-triggered recovery check, not to the model. External MCP clients must provide their own consent and recovery UX.
- Project-specific optional `add_to_cart` arguments include `request_diet`, `spice_required`, `clear_spice`, `min_spice_level` and `max_spice_level`, plus the `restrict` and `clear_spice` operations. `restrict` establishes tighter order-only restrictions without adding a dish. A direct MCP client owns its consent UX. Genie presents a state-bound review before applying numeric spice limits or removing them. Existing tool names and arguments remain available.
- `view_cart()` returns the persistent cart, version and constraints.
- `preview_order()` validates the cart and returns `confirmation_id`, a snapshot, expiry and any high-value requirement.
- `place_order(confirmation_id, high_value_acknowledged_total_paise=null)` places a **simulated** order. For a modelled total above ₹2,000, the caller must provide the exact preview total in paise in the acknowledgement field; ₹2,000 itself does not require it.
- `track_order(order_id)` returns a simulated timeline; alternatively, `track_order(confirmation_id=...)` performs an owner-scoped read-only recovery lookup; `cancel_order(order_id)` cancels only while the simulated state is `PLACED`.

For example, call `add_to_cart` with `{"dish_id":"d4","quantity":2,"budget_paise":50000,"request_allergens":["peanut"]}`, call `preview_order` with `{}`, then pass its returned ID to `place_order` as `{"confirmation_id":"<confirmation_id>"}`. Never share the ID or token.

The cart combines profile diet and allergens with request allergens. Supplying `request_allergens` replaces the prior request-specific list; profile restrictions remain mandatory. Supplying `budget_paise` explicitly sets the current order limit; otherwise the profile default in rupees applies. `reset_constraints=true` explicitly clears request constraints before applying supplied values. Each accepted cart edit increments its version; a failed edit, including a rejected replacement, leaves the cart unchanged. A maximum of 20 items from one restaurant is allowed. Amounts are integer paise. The modelled total is the item subtotal: **delivery fees and taxes are not modelled**, so it is not a real-world payable quote. A hard ETA constraint rejects an unknown or excessive estimate.

Previews expire after 300 seconds. They persist and do not supersede one another, but changes to cart version, profile, prices, dietary metadata, availability, or restaurant status cause placement to fail on revalidation. Successful placement consumes the confirmation and clears the cart atomically. A retry of a consumed confirmation by the same user returns the original order ID and `retry=true`; it does not create another order. SQLite uses `BEGIN IMMEDIATE` and a unique confirmation constraint; tests using separate connections found at most one persisted order per confirmation. This is not an exactly-once delivery guarantee.

The high-value field is an external client's assertion, not proof that a person was asked or approved. Genie shows the preview and requires separate normal and, when applicable, high-value approval actions. A client-provided acknowledgement still does not establish human consent in an external MCP host. Orders here are synthetic records, not real delivery or payment. The simulator advances one state per 60 seconds based on persisted placement time; it survives a service restart by derivation. Cancellation is permitted only before the first transition and is persisted.

Fresh SQLite databases seed the explicitly synthetic fixture with preparation minutes and demonstration coordinates. Optional account coordinates enable ETA. For example, enter 18.52 and 73.856 for a zero-distance demo. The cart uses the longest item preparation time plus great-circle distance at 20 km/h, rounded up to a whole minute. This assumes parallel preparation and omits road routing and live traffic. Missing or invalid inputs yield unknown. Existing databases retain their original catalog, so use a fresh database to exercise the new fixture. Menu data cannot rule out cross-contact.

## Dataset and evaluation readiness

An operator may keep an authorized organizer v1 archive outside the published
source; sharing terms and a complete judging procedure are not established.
The importer and simulator assumptions are described in
[`docs/CATALOG_ADAPTERS.md`](docs/CATALOG_ADAPTERS.md). Do not commit or publish
the archive, imported database or record-level audit until sharing terms are
known. The supplied-intent judge is conservative and does not claim an
organizer score. The latest corrected 2026-12-22 deterministic run attempted all 40
supplied intents: 22 passes, 0 agent failures and 18 indeterminate, with no
blocked cases or evaluator errors and 0/22 measured policy violations. This is not a live Groq run or official score; see
[`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md) for the historical denominator
and limitations.

The V66 provisional evaluation attempted all **40 original intents** through
local Genie with its real MCP server and Groq configured. Across two immutable
V66 source snapshots, **26 outcomes were verified**: four simulated orders
placed after approval, tracked and cancelled, eleven catalog-grounded refusals
or alternatives, six relevant clarification questions, and five discovery
results. Fourteen outcomes remained indeterminate. Unfinished ordering
journeys received no credit. Three completed orders used evaluator-authored
portion confirmation and selection. In the fourth, the evaluator selected a
named dish and explicitly specified one portion after the original Groq turn.
The scenario plans, conversations and catalog remain private.

Two of those 40 selected attempts made a live Groq request, and **one**
reached a verified terminal outcome. The remaining attempts used deterministic
application handling, with real MCP calls where applicable. The target of 25
verified live-model journeys remains open. Separate diagnostic attempts stopped
at a Groq quota signal or an upstream model/tool error. The snapshot with
manifest digest starting `d85280dcb537` supplied 39 cases. The later
snapshot starting `978772ed0aa49` supplied the successful meal journey.
The historical V55 evidence is outside the V66 denominator.

The 40 attempts recorded 122 MCP calls during chat and 150 across chat and
planned workflow actions (3.75 per case), excluding evaluator setup and
observation reads. Mean latency was 1.169 s, p50 0.892 s and p95 2.759 s,
excluding inter-case pacing. Groq reported 5,313 input and 921 output tokens
across two of 49 observed chat turns. Authoritative cost was unavailable.
The evaluator observed zero constraint violations, unauthorized mutations
and duplicate orders. Constraint compliance remains unknown for 14 unresolved
cases. Availability was simulated. The ₹1,000 evaluation default applied
only to profiles that omitted a budget.

In the V64 replay, an ordinary meal request stalled on questions about
portions and optional preferences. V66 routes it to read-only discovery.
Groq returned conditional listings, then an independently authored dish and
portion choice produced a selectable result. Genie required separate cart
and checkout approvals, and the harness verified one stored order, tracking
and cancellation. Two other named orders lacked the requested dish in the
local catalog. The high-value organizer request had no matching local dish
and its saved budget was below the threshold. A separate synthetic checkout
regression verified the second approval. Cases depending on missing meal
categories, a delivery point for ETA, or merchant-instruction judgment remain
unresolved.

The follow-up diagnostic replayed the 14 unresolved inputs in demo mode
against actual local MCP. It added no passes to V66. Thirteen cases remained
indeterminate and one fell outside the demo provider's grammar. Independent
catalog checks confirmed two missing local dish scopes and one missing local
venue. The missing venue means the case did not establish merchant-injection
coverage. The independent MCP regression covers merchant text separately.
The archive also lacks structured meal categories and supplied delivery
points. The replay observed zero unauthorized or duplicate orders and zero
constraint violations, with 26 measured MCP calls (1.86 per case, excluding
setup and observation reads), 0.727 s mean latency and 0.967 s p95. It made
no paid calls. The V66 live-model completion count remains one.

A separate live Groq streaming check used the production settings
`TWIGGY_WORKFLOW_ESTIMATED_TOKEN_LIMIT=20000` and
`TWIGGY_WORKFLOW_OBSERVED_TOKEN_LIMIT=10000`, with
`TWIGGY_GROQ_STREAMING=1`. The local HTTP client received provisional text
at 0.634 s and final text at 1.007 s. The SQLite journal settled 4,233 input
tokens and 403 output tokens. The observed cap applies to accepting the
final response and admitting further actions. Provisional drafts grant no
authority, and failed, missing or exhausted usage blocks subsequent actions.

[`docs/CATALOG_ADAPTERS.md`](docs/CATALOG_ADAPTERS.md) documents the catalog
adapter and assumptions. [`evals/README.md`](evals/README.md) gives the
real-provider task-evaluation command. Missing budget profiles use a labeled
₹500 test default; organizer v1 specifies no budget default.

## Tests and outstanding work

```sh
/tmp/twiggy-venv/bin/python -m unittest discover -s backend/tests -v
```

Integration tests bind loopback, start a real HTTP server, and use the official MCP SDK client. SQLite is the only persistence backend exercised. PostgreSQL support and validation, complete migration tooling, broader real-provider validation, official dataset import, official evaluations and deployment remain open. The organizer dataset, sample intents and tool argument schemas were absent. Public repository creation and eligibility have not been verified. The previous `backend/dev_api.py` and its tests are retained as a historical standalone spike; `backend.app:app` is the normal application entry point.

The interactive browser host was unavailable. Installed headless Chrome passed the demo at 1280×900 and 390×844 with an isolated database. The smoke covers account creation and sign-in on desktop, temporary profile creation on mobile, keyboard focus and approval, overflow, item selection, quantity edits, ordinary and high-value approval, tracking and cancellation. Run `node tools/browser_smoke.mjs http://127.0.0.1:8001 /path/to/existing/screenshot-directory` with Node 22 and sandboxed Chrome. The suite does not cover every accessibility and recovery state.

Run `python -m evals.development --url http://127.0.0.1:8001` against an isolated demo database for eight synthetic scenarios through the official MCP client. The recorded run passed 8/8, observed zero constraint violations, averaged 2.625 calls and 0.122 seconds per scenario, and used no paid provider. Official evaluation is blocked on supplied intents, judging criteria and real provider verification.

See [deployment rehearsal](docs/DEPLOYMENT.md) and [walkthrough](docs/WALKTHROUGH.md).

## Latest acceptance run

- Synthetic Genie HTTP with `TWIGGY_PROVIDER=demo` passed 6/6 with zero
  observed violations, 6.5 MCP calls per scenario across chat turns, about
  0.246 seconds per scenario, and zero provider cost. Run
  `python -m evals.genie_development --url http://127.0.0.1:8001` against an
  isolated demo instance. Direct MCP passed 8/8 with 2.625 calls per case.
- Chrome exercised desktop account signup, sign-in, swap and preview decline
  at 1280×900. At 390×844 it exercised high-value approval, a deliberately
  dropped checkout response and read-only outcome lookup, then tracking and
  cancellation. Restart and expiry also have HTTP and SQLite test coverage.
- The SQLite migration command is `python -m tools.migrate`. It can run
  repeatedly. Use a fresh SQLite path to exercise the current synthetic ETA
  fixture without changing an existing catalog.
- Account session renewal signs in again and retires the previous browser
  session. The recovery cookie may persist beyond authorization exclusively
  to support the existing read-only recovery path. Another browser session
  sees a checkout block if an earlier attempt for that account is unresolved.

The latest local rerun passed six synthetic Genie HTTP cases and eight direct
MCP cases. Genie averaged 6.5 chat-turn MCP calls and 0.241 seconds per case;
no model provider was used. Headless Chrome exercised desktop and mobile
ordering, including a dropped placement response and read-only recovery. The
recovery cookie outlives the eight-hour authorization only to support the
24-hour lookup. An unresolved account reservation blocks a second placement
until its recovery window ends, which is not proof that the earlier attempt
failed. Evaluation failures and unavailable measurements are reported
separately in the synthetic harness.

For a staging MCP check, `python -m tools.mcp_smoke https://STAGING_HOST`
uses the official SDK without printing tokens. The local loopback rehearsal
requires `--allow-loopback-http`. The checked-in systemd and proxy examples
are review templates; external TLS and deployment have not been tested.
An earlier local run passed the staging probe, six synthetic Genie cases,
eight synthetic direct-MCP cases, and deterministic Chrome at 1280×900 and
390×844. No real model or organizer evaluation was run during that earlier local rehearsal.

## Submission evidence checklist

- Local SDK/MCP, SQLite checkout and deterministic Genie scenarios have local
  test evidence. They use synthetic data.
- Local desktop/mobile Chrome has been checked with the deterministic provider;
  screenshots and results do not establish real-model behavior.
- Operator-reported live Groq synthetic cases include two-turn ordering, a
  declined allergen-conflicting swap, a successful safe swap and one
  multi-item ambiguity check. Broader behavior remains unverified.
- The organizer dataset, intents, schemas, judging rules and sharing terms are
  needed for import and at least 25 official end-to-end evaluations.
- A chosen HTTPS staging host, persistent storage and deployment authorization
  are needed for external MCP and browser acceptance. See
  [the staging runbook](docs/DEPLOYMENT.md).
- The authoritative brief unlock time and repository creation/visibility
  evidence are needed to verify the public-repository requirement.

## Local release candidate evidence

Run the regression suite from the project directory with
`/tmp/twiggy-venv/bin/python -m unittest discover -s backend/tests -q`.
The final run passed 60 tests in 15.605 seconds, up from a 56-test baseline.
Coverage includes real SDK calls over local HTTP, SQLite concurrency and
recovery, and mocked model tool calls.

On an isolated SQLite instance at `http://127.0.0.1:8767` with
`TWIGGY_PROVIDER=demo`, these separate acceptance checks passed:

- `python -m tools.mcp_smoke http://127.0.0.1:8767 --allow-loopback-http`
  verified the token endpoint, unauthenticated denial, eight tool schemas and
  isolated empty carts.
- `python -m evals.genie_development --url http://127.0.0.1:8767` passed
  9/9 with zero observed violations, 5.33 MCP calls per chat scenario and
  0.258 seconds per scenario on average. Calls generated by session setup
  and explicit UI actions are excluded from this count.
- `python -m evals.development --url http://127.0.0.1:8767` passed
  8/8 with zero observed violations, 2.625 calls and 0.080 seconds per case
  on average. Neither synthetic run incurred provider cost.
- `node tools/browser_smoke.mjs http://127.0.0.1:8767 SCREENSHOT_DIR`
  passed at 1280×900 and 390×844. The keyboard check now includes focus
  retention after quantity edits. The run also covers two-stage approval
  and recovery after deliberate response loss.

Catalog allergen strings and other malformed lists are treated as unknown.
A cart invalidated by catalog or profile facts exposes its saved quantities
for repair and withholds totals. Reduce or remove affected items and review
a fresh preview. Browser cart edits carry the last displayed cart version,
so a stale tab cannot overwrite a newer edit.

Submission gates remain open. Official evaluation needs the actual dataset, sample intents,
schema, judging rules and sharing terms. External acceptance needs an
authorized HTTPS staging host and persistent storage. Repository eligibility
needs the authoritative unlock time and public repository creation evidence.

The latest acceptance rehearsal passed 61 regression tests in 22.858 seconds.
On an isolated SQLite demo at `http://127.0.0.1:8776`:

- `python -m tools.mcp_smoke http://127.0.0.1:8776 --allow-loopback-http --simulated-checkout`
  passed discovery, isolation, checkout, retry, owner lookup, and cancellation.
- `python -m evals.genie_development --url http://127.0.0.1:8776` passed 9/9
  with zero observed violations, 5.33 chat-turn calls and 0.369 seconds per case.
- `python -m evals.development --url http://127.0.0.1:8776` passed 8/8 with
  zero observed violations, 2.625 calls and 0.129 seconds per case.
- `node tools/browser_smoke.mjs http://127.0.0.1:8776 SCREENSHOT_DIR` passed
  both 1280×900 and 390×844 with the deterministic provider.

These results use synthetic data and local HTTP. See the
[submission evidence and publication checklist](docs/SUBMISSION.md) for
the real model, organizer evaluation, external HTTPS and repository gates.


For a bounded operator-run Groq contract check, start the application on a
loopback URL with the existing Groq configuration and an isolated temporary
SQLite database, then from this directory run:

```bash
read -r -p 'Local Twiggy Genie URL (for example http://127.0.0.1:42204): ' TWIGGY_CHECK_URL
/tmp/twiggy-venv/bin/python -m tools.groq_contract_check --url "$TWIGGY_CHECK_URL"
```

The script requires explicit approval for each synthetic fixture action. It
stops on a provider error, does not place an order or retry mutations, and does
not print credentials or cookies. It reports safe tool labels, status, latency
and token counts when available. Its combined-review and removal interpreters
are application code, not evidence of a model call. Recognized ambiguous
quantity edits are now clarified by application code before a provider call;
unambiguous quantity turns exercise the configured provider. The running API does not
expose the server model ID or a measured cost. Do not interpret a deterministic
`--allow-demo` rehearsal as a live Groq result.

For future model-selected cart calls, the trace may include an allowlisted
operation, synthetic dish ID and rejection category. `mutation_sent` means the
application began an MCP mutation call; it does not prove the server committed
it. Unknown categories are reported as `OTHER` rather than inferred.
